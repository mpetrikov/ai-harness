"""Disposable fixtures for the current supervised store and plan."""

import json
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from dataclasses import replace
from unittest.mock import patch

from harness.planning import Plan
from harness.workflow import SDLC_CONTRACT


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root, capture_output=True, text=True, check=True, timeout=10,
    ).stdout.strip()


def init_git(root):
    git(root, "init", "-q")
    (root / ".gitignore").write_text(".harness/\nrecords/\n")
    git(root, "add", ".gitignore")
    git(root, "commit", "-qm", "Baseline")
    return git(root, "rev-parse", "HEAD")


def bindings(plan):
    active = {item.id: item for group in plan.groups for item in group}
    names = {
        name for item in active.values() for name in (
            *item.required_artifacts, *item.outputs,
            *(name for dep, inputs in item.conditional_dependencies.items() if dep in active for name in inputs),
        )
    }
    return {name: ({"kind": "revision"} if name in {"source-baseline", "integrated-revision"}
                   else {"kind": "files", "paths": [f"records/{name}"]}) for name in sorted(names)}


def writer_ownership(plan):
    writers = {}
    for group in plan.groups:
        for stage in group:
            if stage.modifies_source:
                area = stage.id.split("-")[0]
                approvals = ["requirements-approval", "architecture-approval"]
                if area == "frontend" and "ui-design" in plan.scope:
                    approvals.append("ux-ui-approval")
                writers[stage.id] = {
                    "owner": stage.role,
                    "source": [f"src/{area}"], "tests": [f"tests/{area}"],
                    "operations": ["add", "edit", "delete"], "approvals": approvals,
                }
    return writers


@contextmanager
def tamper(store, *tables):
    """Simulate state corruption while restoring the expected schema for admission."""
    with closing(sqlite3.connect(store.database_path)) as db, db:
        db.execute("BEGIN")
        by_table = {}
        for table in tables:
            triggers = db.execute("SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = ?",
                                  (table,)).fetchall()
            by_table[table] = triggers
            for name, _ in triggers:
                db.execute(f"DROP TRIGGER {name}")
        yield db
        for triggers in by_table.values():
            for _, sql in triggers:
                db.execute(sql)


def replace_record(store, run_id, stage_id, kind, transform):
    with tamper(store, "history") as db:
        sequence, raw = db.execute(
            "SELECT sequence, payload FROM history WHERE run_id = ? AND stage_id = ? AND kind = ?",
            (run_id, stage_id, kind),
        ).fetchone()
        payload = transform(json.loads(raw))
        db.execute("UPDATE history SET payload = ? WHERE run_id = ? AND sequence = ?",
                   (json.dumps(payload), run_id, sequence))


def insert_record(store, run, kind, stage=None, attempt=None, *, iteration=0, **payload):
    if kind == "attempt_started":
        payload = {"checkout": None, "destinations": {}, **payload}
    with tamper(store) as db:
        db.execute(
            """INSERT INTO history (run_id, sequence, kind, iteration, stage_id, attempt_id, payload)
               SELECT ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, ?, ?, ? FROM history WHERE run_id = ?""",
            (run.id, kind, iteration, stage, attempt, json.dumps(payload), run.id),
        )


def component_run(case, store, stages, mapping):
    """Bind a small SDLC reference for tests isolating existing evidence components."""
    names = {name: stage.id for stage in stages for name in stage.outputs}
    inputs = {name for stage in stages for name in stage.required_artifacts}
    stages = tuple(replace(
        stage, workflow_contract=SDLC_CONTRACT, applies_when_any=(),
        dependencies=tuple(dict.fromkeys((*stage.dependencies, *(
            names[name] for name in stage.required_artifacts if name in names
        )))),
        check_id=stage.id if stage.kind == "deterministic_gate" else None,
        required_artifacts=(*stage.required_artifacts, *(sorted(mapping.keys() - names.keys() - inputs) if index == 0 else [])),
    ) for index, stage in enumerate(stages))
    plan = Plan(tuple((stage,) for stage in stages), (), SDLC_CONTRACT)
    case.enterContext(patch("harness.plan_authority.load_workflow", return_value=stages))
    return store.create(plan, artifact_mapping=mapping)

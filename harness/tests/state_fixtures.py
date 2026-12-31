"""Disposable fixtures for the current supervised store and plan."""

import json
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from harness.attempt_artifacts import attempt_directory, read_file
from harness.effect_evidence import Phase
from harness.planning import Plan
from harness.execution import ExecutionRequest, ExecutionResult, ExecutionStatus, execution_evidence
from harness.lifecycle import StageStatus
from harness.orchestration import AdvanceStatus, SequentialOrchestrator
from harness.project_state import private_copy, project_lock
from harness.restricted_worker import RestrictedWorker, WorkspaceCompletion
from harness.run_state import RunExecution, RunStateError, RunStore
from harness.trusted_import import source_binding
from harness.workflow import REVIEW_RESPONSE, SDLC_CONTRACT

_OFFLINE_WORKER = sha256(b"offline-in-process-fixture").hexdigest()
_dispatch = RunExecution._dispatch_agent
_seal = RunExecution._seal_agent


def _dispatch_fixture(execution, adapter, request):
    if execution._stage.output_contract != REVIEW_RESPONSE and execution._workspace is None:
        execution._prepare_workspace_handoff(_OFFLINE_WORKER, {})
    return _dispatch(execution, adapter, request)


def _seal_fixture(execution, worker=None):
    if worker is not None or execution._workspace is None:
        return _seal(execution, worker)
    run, stage = execution.snapshot, execution._stage
    handoff = execution._workspace
    staging = run.project_root / attempt_directory(run.id, handoff.attempt) / "staging"
    files = {f"source/{path}": (data, mode) for path, data, mode in handoff.source}
    staged = []
    for name, paths in execution.output_paths.items():
        if name in execution._evidence["reused_originals"]:
            continue
        for path in paths:
            raw = path.relative_to(staging).as_posix()
            prefix = "source" if source_binding(run, stage, name, raw) else "output"
            # A missing source fixture can carry forward verified start bytes.
            if prefix == "source" and not path.exists() and f"source/{raw}" in files:
                continue
            content = read_file(run.project_root, path.relative_to(run.project_root).as_posix(), internal=True)
            files[f"{prefix}/{raw}"] = (content, 0o644)
            staged.append(path)
    handoff.directory.mkdir()
    (handoff.directory / "intent.json").write_bytes(handoff.intent_bytes())
    captured = {}
    directories = {"output"}
    if handoff.writer:
        directories.add("source")
    for index, (path, (data, mode)) in enumerate(files.items()):
        directories.update(parent.as_posix() for parent in Path(path).parents if parent != Path("."))
        blob = f"blob-{index}"
        (handoff.directory / blob).write_bytes(data)
        captured[path] = {"blob": blob, "size": len(data), "mode": mode, "sha256": sha256(data).hexdigest()}
    metadata = json.dumps({"files": captured, "directories": sorted(directories), "errors": []}).encode()
    (handoff.directory / "capture.json").write_bytes(metadata)
    for path in staged:
        path.unlink()
    worker = object.__new__(RestrictedWorker)
    worker._completed_handoff = WorkspaceCompletion(handoff, sha256(metadata).hexdigest())
    return _seal(execution, worker)


def offline_workers(case, *adapter_types):
    """Exercise the handoff with in-process test doubles and no worker or provider."""
    case.enterContext(patch("harness.attempt_artifacts.admitted_worker_identity", side_effect=lambda adapter:
                            _OFFLINE_WORKER if isinstance(adapter, (Mock, *adapter_types)) else None))
    case.enterContext(patch("harness.attempt_artifacts.verified_worker_effects",
                            side_effect=lambda worker, *handoff: worker == _OFFLINE_WORKER))
    case.enterContext(patch.object(RunExecution, "_dispatch_agent", _dispatch_fixture))
    case.enterContext(patch.object(RunExecution, "_seal_agent", _seal_fixture))


def saved_file(store, run, stage, artifact):
    item = store.inspect(run.id).stages[stage].evidence["artifacts"][artifact]
    [path] = item["files"]
    return store.project_root / path


def staged_file(request, artifact):
    data = json.loads(request.prompt.split("\n\n", 1)[1])
    [path] = data["expected_file_outputs"][artifact]
    return request.cwd / path


def finish_offline_agent(execution):
    def produce(_):
        for name, paths in execution.output_paths.items():
            for path in paths:
                path.write_text(f"Produced {name}")
        return ExecutionResult(ExecutionStatus.SUCCESS, 0.1)

    adapter = Mock()
    adapter.execute.side_effect = produce
    with (patch("harness.attempt_artifacts.admitted_worker_identity", return_value=_OFFLINE_WORKER),
          patch("harness.attempt_artifacts.verified_worker_effects", return_value=True)):
        result = _dispatch_fixture(execution, adapter, ExecutionRequest("fixture", "", execution.snapshot.project_root, 1))
        _seal_fixture(execution)
        execution.finish(StageStatus.SUCCEEDED, {"execution": execution_evidence(result)})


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
    source_paths = {
        f"{scope}-{suffix}": f"{directory}/{scope}/{name}" for scope in ("backend", "frontend")
        for suffix, directory, name in (("changes", "src", "implementation.py"), ("unit-tests", "tests", "test_unit.py"))
    }
    return {name: ({"kind": "revision"} if name in {"source-baseline", "integrated-revision"}
                   else {"kind": "files", "paths": [source_paths.get(name, f"records/{name}")]}) for name in sorted(names)}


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


def assert_invalid_attempt_history(case, store, run_id, stage_id, record, *, alias, other, adapter, error):
    """Require project-wide refusal before original SQLite access."""
    directory = store.database_path.parent

    def state_files():
        return {p.name: p.read_bytes() if p.is_file() else None for p in directory.iterdir()}

    def journal_rows():
        with project_lock(directory, create=False) as project:
            with private_copy(project, project.sources(store.database_path), store.database_path) as db:
                return db.execute("SELECT * FROM history ORDER BY run_id, sequence").fetchall()

    files, rows = state_files(), [tuple(row) for row in journal_rows()]
    reopened, through_alias = RunStore(store.project_root), RunStore(alias)
    attempt = record.attempt_id
    operation = record.evidence["phases"][Phase.WORKER_COMPLETION]["intent"]["operation"]
    with patch("harness.run_state.open_sqlite") as original_open:
        for action in (
            lambda: reopened.inspect(run_id),
            lambda: reopened.inspect_retry(run_id),
            lambda: reopened.resolve_effects(run_id, stage_id, attempt_id=attempt,
                                             operation_id=operation, operator="fixture"),
            lambda: reopened.authorize_retry(run_id, stage_id, predecessor=attempt, operator="fixture",
                                             request_key="new-retry", token="fixture-token"),
        ):
            with case.assertRaisesRegex(RunStateError, error):
                action()
        for candidate, selected in ((reopened, run_id), (through_alias, other)):
            blocked = SequentialOrchestrator(candidate, adapter).advance(selected)
            case.assertIs(blocked.status, AdvanceStatus.BLOCKED)
            case.assertIn(error, blocked.diagnostics)
        original_open.assert_not_called()
    case.assertEqual(state_files(), files)
    case.assertEqual([tuple(row) for row in journal_rows()], rows)


def insert_record(store, run, kind, stage=None, attempt=None, *, iteration=0, **payload):
    if kind == "attempt_started":
        payload = {"checkout": None, "destinations": {}, "originals": {}, "reused_originals": {}, **payload}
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

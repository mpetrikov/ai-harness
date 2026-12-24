"""Project-local state for supervised runs."""

import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .artifacts import ArtifactError, ArtifactEvidence, GitRevisions, publish_file
from .lifecycle import (
    GATE_PASS_VERSION, RecordKind, RunSnapshot, StageStatus,
    _dumps, _gate_pass, _input_links, _loads, _nonblank, _object, _replay, _strings,
    _validate_artifact_records, _validate_outcome,
)
from .plan_authority import PlannedStage, _fixed_plan, encode_plan
from .planning import Plan
from .project_state import InterruptedAttemptError, RunStateError, open_sqlite, private_copy, project_lock
from .project_state import ProjectBusyError as ProjectBusyError
from .workflow import REVIEW_RESPONSE

if TYPE_CHECKING:
    from .approval_evidence import ApprovalReview

SCHEMA_VERSION = 3
_LOCKED_CONNECTIONS: ContextVar[tuple[tuple[Path, sqlite3.Connection], ...]] = ContextVar(
    "harness_locked_connections", default=(),
)


_SCHEMA = {
    "project": """CREATE TABLE project (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        root TEXT NOT NULL
    ) STRICT""",
    "runs": """CREATE TABLE runs (
        id TEXT PRIMARY KEY NOT NULL,
        plan TEXT NOT NULL,
        artifact_mapping TEXT NOT NULL,
        change_refs TEXT NOT NULL
    ) STRICT""",
    "history": f"""CREATE TABLE history (
        run_id TEXT NOT NULL REFERENCES runs(id),
        sequence INTEGER NOT NULL CHECK (sequence > 0),
        kind TEXT NOT NULL CHECK (kind IN ({', '.join(repr(kind.value) for kind in RecordKind)})),
        iteration INTEGER NOT NULL CHECK (iteration >= 0),
        stage_id TEXT,
        attempt_id TEXT,
        payload TEXT NOT NULL,
        PRIMARY KEY (run_id, sequence)
    ) STRICT""",
    "unique_attempt_start": """CREATE UNIQUE INDEX unique_attempt_start ON history (attempt_id)
        WHERE kind = 'attempt_started'""",
}
for table in ("project", "runs", "history"):
    for action in ("UPDATE", "DELETE"):
        trigger = f"{table}_no_{action.lower()}"
        _SCHEMA[trigger] = f"""CREATE TRIGGER {trigger} BEFORE {action} ON {table}
        BEGIN SELECT RAISE(ABORT, 'state records are immutable'); END"""
for table, match in {
    "project": "singleton = NEW.singleton",
    "runs": "id = NEW.id",
    "history": """(run_id = NEW.run_id AND sequence = NEW.sequence) OR
            (NEW.kind = 'attempt_started' AND kind = NEW.kind AND attempt_id = NEW.attempt_id)""",
}.items():
    trigger = f"{table}_no_replace"
    _SCHEMA[trigger] = f"""CREATE TRIGGER {trigger} BEFORE INSERT ON {table}
        WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})
        BEGIN SELECT RAISE(ABORT, 'state records are immutable'); END"""


def _validate_version(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema version {version}; expected {SCHEMA_VERSION}")


def _verify_completion(
    run: RunSnapshot, stage: PlannedStage, attempt_id: str, started: Mapping[str, object],
    revisions: Mapping[str, str], claimed: object = None, *, check_checkout: bool = True,
) -> dict[str, dict]:
    from .stage_evidence import completion_evidence, verify_production

    expected = _validate_artifact_records(claimed, stage.outputs) if claimed is not None else None
    if stage.output_contract == REVIEW_RESPONSE:
        from .reviewer import review_destinations

        publication = started.get("review_publication")
        if publication is None or (expected is not None and expected != publication):
            raise ArtifactError("Completion requires both outputs from the recorded Harness review publication")
        review_destinations(run, stage, fresh=False)
        expected = publication
    actual = completion_evidence(run, stage, started["inputs"], revisions, check_checkout=check_checkout)
    if expected is not None and actual != expected:
        raise ArtifactError("Output evidence differs from the declared files or revisions")
    verify_production(run, stage, attempt_id, started, actual)
    return actual


def _output_revisions(artifacts: Mapping[str, dict]) -> dict[str, str]:
    return {name: item["revision"] for name, item in artifacts.items() if item["kind"] == "revision"}


def operator_identity() -> str:
    from pwd import getpwuid

    uid = os.geteuid()
    try:
        return getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _invalidation(reason: str) -> dict[str, str]:
    return {"reason": reason, "recorded_at": datetime.now(timezone.utc).isoformat()}


def _approval_staleness(
    db: sqlite3.Connection | None, run: RunSnapshot, stage: PlannedStage,
    review: "ApprovalReview | None" = None, error: ArtifactError | None = None,
) -> str | None:
    from .stage_evidence import capture_outputs

    record = run.stages[stage.id]
    if record.status is not StageStatus.SUCCEEDED:
        return None
    saved = record.evidence
    if "approval_invalidation" in saved:
        return saved["approval_invalidation"]["reason"]
    try:
        if error is not None:
            raise error
        assert review is not None
        if saved["approval"]["review_id"] != review.review_id or saved["inputs"] != {
            name: asdict(item) for name, item in review.inputs.items()
        }:
            raise ArtifactError("reviewed evidence has changed")
        if saved["artifacts"] != capture_outputs(run, stage, {}, GitRevisions(run.project_root)):
            raise ArtifactError("the decision artifact has changed")
    except ArtifactError as exc:
        reason = str(exc)
        if db is not None:
            invalidation = {
                **_invalidation(reason), "review_id": saved["approval"]["review_id"], "operator": operator_identity(),
            }
            with db:
                _append(db, run, RecordKind.APPROVAL_INVALIDATED, stage.id, payload=invalidation)
                _verified_transition(db, run)
            run.stages[stage.id] = replace(record, evidence={**saved, "approval_invalidation": invalidation})
        return reason
    return None


def _verify_gates(db: sqlite3.Connection | None, run: RunSnapshot, stage: PlannedStage | None) -> None:
    from .approval_evidence import build_review
    from .stage_evidence import verify_checkout, verify_input_checkout, verify_saved_production

    git = GitRevisions(run.project_root)
    prerequisites = run.prerequisites(stage)
    # Another commit can change the working copies of tracked artifacts. Check
    # the commit before using those copies to decide whether to invalidate evidence.
    for gate in prerequisites:
        record = run.stages[gate.id]
        if gate.kind != "deterministic_gate" or record.status is not StageStatus.SUCCEEDED:
            continue
        artifacts = _gate_pass(record.evidence["gate_pass"], gate, record.attempt_id)
        if "gate_invalidation" in record.evidence:
            continue
        revision = _output_revisions(artifacts).get("integrated-revision")
        if revision is None:
            continue
        try:
            git.verify(revision)
        except ArtifactError:
            continue  # Durable verification below records the invalid revision.
        verify_checkout(git, "integrated-revision", revision, clean=False)
    failures: dict[str, ArtifactError] = {}
    revisions: set[str] = set()
    reviews = []
    prior = run.plan if stage is None else run.plan[:run.plan.index(stage)]
    for agent in prior:
        if agent.kind != "agent" or run.stages[agent.id].status is not StageStatus.SUCCEEDED:
            continue
        try:
            verify_saved_production(run, agent)
        except ArtifactError as exc:
            failures[agent.id] = ArtifactError(f"Agent stage {agent.id!r} lacks valid production evidence: {exc}")
    for gate in prerequisites:
        record = run.stages[gate.id]
        if record.status is not StageStatus.SUCCEEDED:
            continue
        saved = record.evidence
        if gate.kind == "approval":
            error = next((failures[item.id] for item in run.prerequisites(gate) if item.id in failures), None)
            review = None
            if error is None:
                try:
                    review = build_review(run, gate)
                except ArtifactError as exc:
                    error = exc
            reason = _approval_staleness(db, run, gate, review, error)
            if reason is not None:
                failures[gate.id] = ArtifactError(f"Approval {gate.id!r} is stale: {reason}")
            elif "pending_approval" in saved:
                failures[gate.id] = ArtifactError(f"Approval {gate.id!r} has a pending decision")
            elif review is not None:
                reviews.append(review)
            continue
        if gate.kind != "deterministic_gate":
            continue
        if "gate_invalidation" in saved:
            failures[gate.id] = ArtifactError(f"Gate {gate.id!r} is stale: {saved['gate_invalidation']['reason']}")
            continue
        try:
            assert record.attempt_id is not None
            outputs = _output_revisions(saved["artifacts"])
            _verify_completion(
                run, gate, record.attempt_id, saved, outputs, saved["artifacts"],
                check_checkout=False,
            )
            if "integrated-revision" in outputs:
                revisions.add(outputs["integrated-revision"])
        except ArtifactError as exc:
            if db is not None:
                invalidated = {**saved, "gate_invalidation": _invalidation(str(exc))}
                with db:
                    _append(db, run, RecordKind.GATE_INVALIDATED, gate.id, payload=invalidated["gate_invalidation"])
                    _verified_transition(db, run)
                run.stages[gate.id] = replace(record, evidence=invalidated)
            failures[gate.id] = ArtifactError(f"Gate {gate.id!r} is stale: {exc}")
    if failures:
        raise next(iter(failures.values()))
    for revision in sorted(revisions):
        verify_checkout(git, "integrated-revision", revision)
    for review in reviews:
        verify_input_checkout(run, review.inputs, git)


def review_approval(
    run: RunSnapshot, stage: PlannedStage, db: sqlite3.Connection | None = None,
) -> "ApprovalReview":
    from .approval_evidence import build_review
    from .stage_evidence import CheckoutDriftError, verify_input_checkout

    try:
        _verify_gates(db, run, stage)
        review = build_review(run, stage)
    except CheckoutDriftError:
        raise
    except ArtifactError as exc:
        _approval_staleness(db, run, stage, error=exc)
        raise
    reason = _approval_staleness(db, run, stage, review)
    verify_input_checkout(run, review.inputs, GitRevisions(run.project_root))
    pending = run.stages[stage.id].evidence.get("pending_approval")
    return replace(review, stale_reason=reason, pending_decision=pending["approval"] if pending else None)


def _snapshot(db: sqlite3.Connection, root: Path, row: sqlite3.Row) -> RunSnapshot:
    if not _nonblank(row["id"]):
        raise ValueError("invalid run identity")
    mapping = _object(_loads(row["artifact_mapping"]))
    refs = _strings(_loads(row["change_refs"]))
    authority = _fixed_plan(_loads(row["plan"]), mapping, root)
    return _replay(row["id"], root, authority, mapping, refs, db.execute(
        "SELECT * FROM history WHERE run_id = ? ORDER BY sequence", (row["id"],),
    ))


def _append(
    db: sqlite3.Connection, run: RunSnapshot, kind: RecordKind, stage_id: str | None = None,
    *, attempt_id: str | None = None, payload: Mapping[str, object] | None = None,
) -> None:
    db.execute(
        """INSERT INTO history (run_id, sequence, kind, iteration, stage_id, attempt_id, payload)
           SELECT ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, ?, ?, ? FROM history WHERE run_id = ?""",
        (run.id, kind, run.iteration, stage_id, attempt_id, _dumps(dict(payload or {})), run.id),
    )


def _verified_transition(db: sqlite3.Connection, run: RunSnapshot, *, complete: bool = False) -> RunSnapshot:
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run.id,)).fetchone()
    current = _snapshot(db, run.project_root, row)
    if complete and current.next_stage() is None and not current.complete:
        _append(db, current, RecordKind.COMPLETE)
        return _snapshot(db, run.project_root, row)
    return current


class RunStore:
    """Keep every run for one canonical project in one SQLite database."""

    def __init__(self, project_root: Path):
        try:
            self.project_root = Path(project_root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RunStateError(f"Invalid project root {project_root}: {exc}") from exc
        if not self.project_root.is_dir():
            raise RunStateError(f"Project root is not a directory: {self.project_root}")
        self._directory = self.project_root / ".harness"
        self.database_path = self._directory / "runs.sqlite3"

    @contextmanager
    def _database(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        path = self.database_path
        admitted = False
        try:
            with project_lock(self._directory, create=create) as project:
                sources = project.sources(path)
                new = not sources
                if new:
                    if not create:
                        raise RunStateError(f"Missing state database {path}")
                    fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                                 dir_fd=project.directory)
                    os.close(fd)
                    project.verify()
                else:
                    with private_copy(project, sources, path) as copy:
                        expected = self._validate_database(copy)
                    project.verify_sources(sources, path)

                with open_sqlite(path) as db:
                    db.execute("PRAGMA recursive_triggers = ON")
                    db.execute("PRAGMA synchronous = FULL")
                    if new:
                        if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                            raise ValueError("SQLite WAL mode is unavailable")
                        with db:
                            db.execute("BEGIN")
                            for statement in _SCHEMA.values():
                                db.execute(statement)
                            db.execute("INSERT INTO project VALUES (1, ?)", (str(self.project_root),))
                            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    else:
                        db.execute("BEGIN")
                        actual = self._validate_database(db)
                        if actual != expected:
                            raise ValueError("recovered store differs from the verified SQLite copy")
                        db.commit()
                    admitted = True
                    token = _LOCKED_CONNECTIONS.set((*_LOCKED_CONNECTIONS.get(), (self.database_path, db)))
                    try:
                        yield db
                    finally:
                        _LOCKED_CONNECTIONS.reset(token)
        except ProjectBusyError:
            raise
        except (RunStateError, OSError, sqlite3.Error, ValueError, KeyError, TypeError, RecursionError) as exc:
            if admitted and not isinstance(exc, sqlite3.Error):
                raise
            raise RunStateError(f"Cannot use state database {path} (expected schema {SCHEMA_VERSION}): {exc}") from exc

    def _validate_database(self, db: sqlite3.Connection) -> tuple:
        _validate_version(db)
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            raise ValueError("the current state schema requires WAL mode")
        if [row[0] for row in db.execute("PRAGMA integrity_check")] != ["ok"]:
            raise ValueError("SQLite integrity check failed")
        schema = dict(db.execute("SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL"))
        if schema != _SCHEMA or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("invalid run state schema or references")
        root = db.execute("SELECT root FROM project WHERE singleton = 1").fetchone()
        if root is None or root["root"] != str(self.project_root):
            raise ValueError(f"state belongs to a different or missing project root; expected {self.project_root}")
        rows = db.execute("SELECT * FROM runs ORDER BY id").fetchall()
        snapshots = [_snapshot(db, self.project_root, row) for row in rows]
        if any(run.next_stage() is None and not run.complete for run in snapshots):
            raise ValueError("missing terminal completion record")
        for baseline in {run.baseline for run in snapshots if run.baseline is not None}:
            GitRevisions(self.project_root).verify(baseline)
        in_progress = sum(record.status is StageStatus.IN_PROGRESS
                          for run in snapshots for record in run.stages.values())
        if in_progress > 1:
            raise ValueError("more than one in-progress attempt in project state")
        history = tuple(tuple(row) for row in db.execute("SELECT * FROM history ORDER BY run_id, sequence"))
        return tuple(tuple(row) for row in rows), history

    def _run(self, db: sqlite3.Connection, run_id: str) -> RunSnapshot:
        row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise RunStateError(f"Unknown run {run_id!r} in project {self.project_root}")
        return _snapshot(db, self.project_root, row)

    def create(
        self, plan: Plan, *, artifact_mapping: Mapping[str, object], change_refs: Sequence[str] = (),
        ownership: Mapping[str, object] | None = None, baseline: str | None = None,
    ) -> RunSnapshot:
        try:
            mapping = _dumps(dict(artifact_mapping))
            refs = list(change_refs)
            _strings(refs)
            encoded_plan = _dumps(encode_plan(plan, self.project_root, dict(ownership or {}), baseline))
            _fixed_plan(_loads(encoded_plan), _object(_loads(mapping)), self.project_root)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
            raise RunStateError(f"Invalid supervised plan: {exc}") from exc
        run_id = uuid4().hex
        with self._database(create=True) as db:
            with db:
                db.execute("INSERT INTO runs VALUES (?, ?, ?, ?)", (run_id, encoded_plan, mapping, _dumps(refs)))
            return self._run(db, run_id)

    def inspect(self, run_id: str) -> RunSnapshot:
        # An in-process callback can inspect the already admitted store without reopening SQLite.
        for path, db in _LOCKED_CONNECTIONS.get():
            if path == self.database_path:
                return self._run(db, run_id)
        with self._database() as db:
            return self._run(db, run_id)

    @contextmanager
    def execution(self, run_id: str) -> Iterator["RunExecution"]:
        """Hold the project lock while the caller checks and records one attempt."""
        with self._database() as db:
            run = self._run(db, run_id)
            for row in db.execute("SELECT * FROM runs"):
                other = _snapshot(db, self.project_root, row)
                if other.holds:
                    raise InterruptedAttemptError(f"Project {self.project_root} has unresolved effects for "
                                                  f"attempt {other.holds[0]} in run {other.id}")
            if run.stopped:
                raise RunStateError(f"Run {run_id} is stopped")
            if run.authorized_retries or run.iteration:
                raise RunStateError("Dispatch of authorized retries and remediation requires later lifecycle gates")
            yield RunExecution(db, run)

    def resolve_interrupted(
        self,
        run_id: str,
        stage_id: str,
        *,
        attempt_id: str,
        operator: str,
        prior_work_stopped: bool,
        evidence: Mapping[str, object] | None = None,
        stop_run: bool = False,
    ) -> RunSnapshot:
        if prior_work_stopped is not True or not _nonblank(operator):
            raise RunStateError("The operator must confirm that prior work has stopped")
        if type(stop_run) is not bool or (stop_run and evidence is not None):
            raise RunStateError("Choose either verified completion or stopping the run")
        resolution = {
            "operator": operator,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "prior_work_stopped": True,
        }
        with self._database() as db:
            run = self._run(db, run_id)
            record = run.stages.get(stage_id)
            if record is None or record.status is not StageStatus.IN_PROGRESS or record.attempt_id != attempt_id:
                raise RunStateError(f"No matching interrupted attempt for run {run_id}, stage {stage_id}")
            stage = run.require_next_stage(stage_id, StageStatus.IN_PROGRESS)
            if not stop_run:
                try:
                    _verify_gates(db, run, stage)
                    if stage.kind == "agent":
                        raise ValueError("Agent recovery requires verified completion and effect evidence")
                    if not isinstance(evidence, Mapping) or set(evidence) != {"artifacts"}:
                        raise ValueError("Verified completion requires declared artifact evidence")
                    claimed = _validate_artifact_records(evidence["artifacts"], stage.outputs)
                    trusted = _gate_pass(record.evidence.get("gate_pass"), stage, attempt_id)
                    if trusted != claimed:
                        raise ValueError("Recovery evidence differs from the recorded trusted gate pass")
                    result = {"artifacts": _verify_completion(
                        run, stage, attempt_id, record.evidence, _output_revisions(claimed), claimed,
                    )}
                except ValueError as exc:
                    raise RunStateError(f"Cannot recover {stage_id!r}: {exc}") from exc
            else:
                result = {}
            with db:
                if stop_run and stage.kind == "agent":
                    _append(db, run, RecordKind.HOLD, stage_id, attempt_id=attempt_id,
                            payload={"reason": "External effects remain unverified after interruption"})
                _append(db, run, RecordKind.OUTCOME, stage_id, attempt_id=attempt_id, payload={
                    "status": StageStatus.STOPPED if stop_run else StageStatus.SUCCEEDED,
                    "evidence": result, "resolution": resolution, "failure_kind": "terminal" if stop_run else None,
                })
                return _verified_transition(db, run, complete=True)


class RunExecution:
    """Record one attempt while the caller holds the project lock."""

    def __init__(self, db: sqlite3.Connection, snapshot: RunSnapshot):
        self._db = db
        self.snapshot = snapshot
        self._stage: PlannedStage | None = None
        self._attempt_id: str | None = None
        self.inputs: dict[str, ArtifactEvidence] = {}
        self.output_paths: dict[str, tuple[Path, ...]] = {}
        self._evidence: dict[str, object] = {}
        self._finished = False

    def start(self, stage_id: str) -> str:
        from .stage_evidence import prepare_outputs, resolve_inputs

        if self._stage is not None or self._finished:
            raise RunStateError("This execution already started an attempt")
        stage = self.snapshot.require_next_stage(stage_id, StageStatus.PENDING)
        if stage.kind == "approval":
            raise RunStateError(f"Stage {stage_id!r} requires a human decision")
        self.verify_gates(stage)
        root = self.snapshot.project_root
        git = GitRevisions(root)
        inputs = resolve_inputs(self.snapshot, stage, git)
        checkout = git.head() if os.path.lexists(root / ".git") else None
        paths, starting = prepare_outputs(self.snapshot, stage, inputs)
        evidence = {"inputs": {name: asdict(item) for name, item in inputs.items()}, "starting_outputs": starting}
        attempt_id = uuid4().hex
        with self._db:
            _append(self._db, self.snapshot, RecordKind.START, stage_id, attempt_id=attempt_id, payload={
                **evidence, "links": _input_links(self.snapshot, stage), "claim": None, "checkout": checkout,
                "destinations": {name: self.snapshot.artifact_mapping[name].get("paths", []) for name in stage.outputs},
            })
            _verified_transition(self._db, self.snapshot)
        self._stage = stage
        self._attempt_id = attempt_id
        self.inputs = inputs
        self.output_paths = paths
        self._evidence = evidence
        return attempt_id

    def verify_gates(self, stage: PlannedStage | None) -> None:
        _verify_gates(self._db, self.snapshot, stage)

    def _require_approval(self, stage: PlannedStage, *, approved: bool) -> None:
        stage_id = stage.id
        if self._stage is not None or self._finished:
            raise RunStateError("This execution already recorded a transition")
        status = self.snapshot.stages[stage_id].status
        if status is StageStatus.PENDING:
            self.snapshot.require_next_stage(stage_id, status)
            return
        if status is not StageStatus.SUCCEEDED:
            raise RunStateError(f"Approval {stage_id!r} has already been rejected")
        later = self.snapshot.plan[self.snapshot.plan.index(stage) + 1:]
        if stage_id in self.snapshot.approval_uses or (
            not approved and any(self.snapshot.stages[item.id].started_order is not None for item in later)
        ):
            raise RunStateError(f"Approval {stage_id!r} affects work that has already started. Create a new run")

    def review_approval(self, stage: PlannedStage) -> "ApprovalReview":
        return review_approval(self.snapshot, stage, self._db)

    def record_approval(
        self, stage_id: str, *, approved: bool, operator: str, review_id: str,
    ) -> dict[str, str]:
        """Record or reconcile a decision under the project lock."""
        from .approval_evidence import receipt_content, receipt_outputs
        from .stage_evidence import capture_outputs

        if type(approved) is not bool:
            raise RunStateError("Approval decision must be a boolean")
        if not all(_nonblank(value) for value in (stage_id, operator, review_id)):
            raise RunStateError("Approval requires a stage ID, operator and review ID")
        run = self.snapshot
        stage = next((item for item in run.plan if item.id == stage_id and item.kind == "approval"), None)
        if stage is None:
            raise RunStateError(f"Stage {stage_id!r} is unavailable for an approval decision")
        if run.stages[stage_id].status is StageStatus.PENDING:
            run.require_next_stage(stage_id, StageStatus.PENDING)
        review = self.review_approval(stage)
        self._require_approval(stage, approved=approved)
        if review.review_id != review_id:
            raise RunStateError(f"Approval {stage_id!r} review has changed. Inspect and review it again")

        inputs = {name: asdict(item) for name, item in review.inputs.items()}
        decision = {
            "decision": "approve" if approved else "reject",
            "operator": operator,
            "review_id": review_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        record = run.stages[stage_id]
        pending = record.evidence.get("pending_approval")
        if pending is not None and (
            not approved or pending["approval"]["operator"] != operator or pending["approval"]["review_id"] != review_id
        ):
            raise RunStateError(f"Approval {stage_id!r} has a pending decision. Use its original action and review ID")

        artifacts = {}
        if approved:
            content = receipt_content(run.id, stage_id, review_id, inputs, operator)
            paths, artifacts = receipt_outputs(run, stage, review, content)
            if pending is None:
                pending = {"approval": decision, "inputs": inputs, "artifacts": artifacts, "receipt": content}
                with self._db:
                    _append(self._db, run, RecordKind.APPROVAL_PENDING, stage_id, payload={
                        "evidence": pending, "links": _input_links(run, stage),
                    })
                    _verified_transition(self._db, run)
                run.stages[stage_id] = replace(record, evidence={**record.evidence, "pending_approval": pending})
            elif (pending["inputs"], pending["artifacts"], pending["receipt"]) != (inputs, artifacts, content):
                raise ArtifactError(f"Approval {stage_id!r} pending evidence or receipt paths have changed")
            decision = pending["approval"]
            for files in paths.values():
                for path in files:
                    publish_file(path, pending["receipt"].encode())
            if self.review_approval(stage).review_id != review_id:
                raise ArtifactError(f"Approval {stage_id!r} review changed during publication")
            if capture_outputs(run, stage, {}, GitRevisions(run.project_root)) != artifacts:
                raise ArtifactError(f"Approval {stage_id!r} receipts changed during publication")

        with self._db:
            _append(self._db, run, RecordKind.APPROVAL, stage_id, payload={
                "evidence": {"approval": decision, "inputs": inputs, "artifacts": artifacts},
                "links": _input_links(run, stage),
            })
            _verified_transition(self._db, run, complete=True)
        self._finished = True
        return decision

    def _record_gate_pass(
        self, revisions: Mapping[str, str], published: Mapping[str, ArtifactEvidence] | None = None,
    ) -> None:
        from .stage_evidence import artifact_binding

        stage = self._stage
        if stage is None or stage.kind != "deterministic_gate" or self._finished or "gate_pass" in self._evidence:
            raise RunStateError("This execution has no unrecorded deterministic gate result")
        assert self._attempt_id is not None
        bindings = {name: artifact_binding(self.snapshot, name) for name in stage.outputs}
        revision_names = {name for name, binding in bindings.items() if binding.kind == "revision"}
        if not isinstance(revisions, Mapping) or revisions.keys() != revision_names:
            raise ArtifactError("Trusted revision claims must match the declared revision outputs")
        published = {} if published is None else published
        if not isinstance(published, Mapping) or not all(
            name in bindings and bindings[name].kind == "files" and isinstance(item, ArtifactEvidence)
            for name, item in published.items()
        ):
            raise ArtifactError("Published evidence must reference declared file outputs")
        try:
            claimed = _validate_artifact_records(
                {name: asdict(item) for name, item in published.items()}, tuple(published),
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise ArtifactError(f"Invalid published output evidence: {exc}") from exc
        artifacts = _verify_completion(self.snapshot, stage, self._attempt_id, self._evidence, revisions)
        for name, item in claimed.items():
            if artifacts.get(name) != item:
                raise ArtifactError(f"Published output {name!r} differs from the trusted result")
        gate_pass = {"version": GATE_PASS_VERSION, "attempt_id": self._attempt_id, "artifacts": artifacts}
        _gate_pass(gate_pass, stage, self._attempt_id)
        evidence = {**self._evidence, "gate_pass": gate_pass}
        self._write_checkpoint(RecordKind.GATE_PASS, gate_pass)
        self._evidence = evidence

    def _record_review_publication(self, published: Mapping[str, ArtifactEvidence]) -> None:
        stage = self._stage
        if (
            stage is None or stage.output_contract != REVIEW_RESPONSE or self._attempt_id is None
            or self._finished or "review_publication" in self._evidence
        ):
            raise RunStateError("This execution cannot record a review publication")
        claimed = {name: asdict(item) for name, item in published.items()}
        evidence = {**self._evidence, "review_publication": claimed}
        _verify_completion(self.snapshot, stage, self._attempt_id, evidence, {}, claimed)
        self._write_checkpoint(RecordKind.REVIEW_PUBLICATION, claimed)
        self._evidence = evidence

    def finish(self, status: StageStatus, evidence: Mapping[str, object]) -> None:
        stage = self._stage
        if stage is None or self._finished:
            raise RunStateError("This execution has no unfinished attempt")
        if type(status) is not StageStatus or status not in (
            StageStatus.SUCCEEDED, StageStatus.FAILED, StageStatus.TIMED_OUT,
        ):
            raise RunStateError(f"Invalid final attempt status: {status}")
        if not isinstance(evidence, Mapping) or evidence.keys() - {
            "diagnostics", "execution", "completion_error",
        }:
            raise RunStateError("Completion evidence is recorded by the run store")
        try:
            _validate_outcome(stage, status, evidence)
        except ValueError as exc:
            raise RunStateError(str(exc)) from exc
        saved = dict(evidence)
        if status is StageStatus.SUCCEEDED:
            assert self._attempt_id is not None
            self.verify_gates(stage)
            claimed = None
            if stage.kind == "deterministic_gate":
                gate_pass = self._evidence.get("gate_pass")
                try:
                    claimed = _gate_pass(gate_pass, stage, self._attempt_id)
                except ValueError as exc:
                    raise ArtifactError(str(exc)) from exc
            saved["artifacts"] = _verify_completion(
                self.snapshot, stage, self._attempt_id, self._evidence, _output_revisions(claimed or {}), claimed,
            )
        self._write_outcome(status, saved)
        self._finished = True

    def _write_checkpoint(self, kind: RecordKind, payload: Mapping[str, object]) -> None:
        assert self._stage is not None and self._attempt_id is not None
        with self._db:
            _append(self._db, self.snapshot, kind, self._stage.id, attempt_id=self._attempt_id, payload=payload)
            _verified_transition(self._db, self.snapshot)

    def _write_outcome(self, status: StageStatus, evidence: Mapping[str, object]) -> None:
        stage, attempt_id = self._stage, self._attempt_id
        assert stage is not None and attempt_id is not None
        try:
            with self._db:
                if stage.kind == "agent" and status is not StageStatus.SUCCEEDED:
                    _append(self._db, self.snapshot, RecordKind.HOLD, stage.id, attempt_id=attempt_id,
                            payload={"reason": "External effects remain unverified after failure"})
                _append(self._db, self.snapshot, RecordKind.OUTCOME, stage.id, attempt_id=attempt_id, payload={
                    "status": status, "evidence": evidence, "resolution": None,
                    "failure_kind": None if status is StageStatus.SUCCEEDED else "terminal",
                })
                _verified_transition(self._db, self.snapshot, complete=True)
        except (sqlite3.Error, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise RunStateError(f"Cannot write attempt outcome for run {self.snapshot.id}: {exc}") from exc

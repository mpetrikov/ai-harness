"""Project-local state for supervised runs."""

import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from . import attempt_artifacts, effect_evidence
from .effect_evidence import Fact, FailureKind, Phase, PhaseJournalError
from .artifacts import ArtifactError, ArtifactEvidence, GitRevisions, publish_new_file, require_untracked_artifact_storage
from .execution import ExecutionRequest, ExecutionStatus, execution_evidence
from .lifecycle import (
    GATE_PASS_VERSION, RecordKind, RetryAuthorization, RunSnapshot, StageRecord, StageStatus,
    _check_prerequisites, _retry_refusal, _retry_remaining, _retry_token,
    _dumps, _gate_pass, _input_links, _loads, _nonblank, _object, _replay, _strings,
    _validate_artifact_records, _validate_outcome, agent_acquisition, publication_manifest,
)
from .plan_authority import PlannedStage, _fixed_plan, encode_plan
from .planning import Plan
from .project_state import InterruptedAttemptError, RunStateError, open_sqlite, private_copy, project_lock
from .project_state import ProjectBusyError as ProjectBusyError
from .workflow import REVIEW_RESPONSE

if TYPE_CHECKING:
    from .approval_evidence import ApprovalReview
    from .remediation import RemediationEligibility
    from .restricted_worker import RestrictedWorker

SCHEMA_VERSION = 8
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
    actual = completion_evidence(run, stage, started, revisions, check_checkout=check_checkout)
    if expected is not None and actual != expected:
        raise ArtifactError("Output evidence differs from the declared files or revisions")
    verify_production(run, stage, attempt_id, started, actual)
    if stage.kind == "agent":
        from .stage_evidence import verify_sealed_publication

        verify_sealed_publication(run, stage, attempt_id, started, check_checkout=check_checkout)
    return actual


def _verify_negative_gate(
    run: RunSnapshot, stage: PlannedStage, started: Mapping[str, object], *, check_checkout: bool = True,
) -> tuple[str, ...]:
    from .stage_evidence import quality_defects, resolve_inputs, verify_original_index

    inputs = resolve_inputs(run, stage, GitRevisions(run.project_root), check_checkout=check_checkout)
    if {name: asdict(item) for name, item in inputs.items()} != started["inputs"]:
        raise ArtifactError("Quality Gate inputs changed after the attempt started")
    verify_original_index(run, started["originals"])
    defects = quality_defects(run, inputs)
    if not defects:
        raise ArtifactError("A negative Quality Gate requires verified actionable defects")
    return defects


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
    from .stage_evidence import verify_original_index

    record = run.stages[stage.id]
    if record.status is not StageStatus.SUCCEEDED:
        return None
    saved = record.evidence
    if "approval_invalidation" in saved:
        return saved["approval_invalidation"]["reason"]
    try:
        if error is not None:
            raise error
        require_untracked_artifact_storage(run.project_root)
        assert review is not None
        if saved["approval"]["review_id"] != review.review_id or saved["inputs"] != {
            name: asdict(item) for name, item in review.inputs.items()
        }:
            raise ArtifactError("reviewed evidence has changed")
        verify_original_index(run, saved["originals"])
        verify_original_index(run, saved["artifacts"])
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
        for prerequisite in prerequisites:
            if prerequisite.kind == "deterministic_gate" and prerequisite.id in failures:
                raise failures[prerequisite.id]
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
    authority = _fixed_plan(_loads(row["plan"]), mapping)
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


@dataclass(frozen=True)
class RetryEligibility:
    run_id: str
    stage_id: str | None
    iteration: int
    predecessor: str | None
    stage_remaining: int
    run_remaining: int
    holds: tuple[str, ...]
    reason: str
    token: str | None = None
    detail: str = ""


class RetryRefused(RunStateError):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _project_holds(db: sqlite3.Connection, root: Path) -> dict[str, str]:
    return {
        attempt: row["id"] for row in db.execute("SELECT * FROM runs") for attempt in _snapshot(db, root, row).holds
    }


def _reused_originals(run: RunSnapshot, stage: PlannedStage) -> dict:
    return {
        name: {raw: sha256(attempt_artifacts.read_file(run.project_root, raw)).hexdigest()
               for raw in run.artifact_mapping[name]["paths"]}
        for name in stage.outputs if run.artifact_mapping[name].get("reuse_original")
    }


def _verify_retry_bindings(
    run: RunSnapshot, stage: PlannedStage, predecessor: StageRecord,
) -> dict[str, ArtifactEvidence]:
    from .stage_evidence import resolve_inputs, verify_original_index

    _check_prerequisites(run, stage)
    saved = predecessor.evidence
    git = GitRevisions(run.project_root)
    checkout = git.head(clean=stage.modifies_source) if os.path.lexists(run.project_root / ".git") else None
    inputs = resolve_inputs(run, stage, git)
    if (checkout != saved["checkout"] or _input_links(run, stage) != saved["links"]
            or {name: asdict(item) for name, item in inputs.items()} != saved["inputs"]
            or _reused_originals(run, stage) != saved["reused_originals"]):
        raise ArtifactError("Retry inputs or checkout differ from the verified predecessor start")
    if checkout is not None:
        git.verify_retained(run.id, checkout)
    verify_original_index(run, saved["originals"])
    return inputs


def _retry_eligibility(
    run: RunSnapshot, holds: Mapping[str, str], *, db: sqlite3.Connection | None = None,
) -> RetryEligibility:
    stage = run.next_stage()
    record = run.stages[stage.id] if stage else None
    if run.pending_retry:
        record = run.pending_retry.predecessor
    stage_remaining, run_remaining = _retry_remaining(run, stage)
    eligibility = RetryEligibility(run.id, stage.id if stage else None, run.iteration,
                                   record.attempt_id if record else None, stage_remaining, run_remaining,
                                   tuple(sorted(holds)),
                                   reason="no_failed_predecessor")
    if holds:
        return replace(eligibility, reason="project_effect_hold")
    if run.stopped or run.complete or stage is None or record is None or record.attempt_id is None:
        return eligibility
    if run.pending_retry:
        return replace(eligibility, reason="retry_already_reserved")
    if reason := _retry_refusal(run, stage, record):
        return replace(eligibility, reason=reason)
    try:
        _verify_gates(db, run, stage)
        _verify_retry_bindings(run, stage, record)
    except ValueError as exc:
        return replace(eligibility, reason="stale_retry_bindings", detail=str(exc))
    return replace(eligibility, reason="eligible", token=_retry_token(run, stage, record, run.history_version))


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
        from .approval_evidence import approved_writer_ownership
        from .stage_evidence import verify_sealed_publication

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
        for seal, outcome in db.execute(
            """SELECT seal.payload, outcome.payload FROM history AS seal
               JOIN history AS outcome USING (run_id, attempt_id)
               WHERE seal.kind = ? AND outcome.kind = ?""",
            (RecordKind.PUBLICATION, RecordKind.OUTCOME),
        ):
            if _loads(outcome)["status"] != StageStatus.SUCCEEDED:
                continue
            checkpoint = _loads(seal)
            if not attempt_artifacts.verified_worker_effects(
                checkpoint["owner"], checkpoint["run_id"], checkpoint["stage_id"], checkpoint["attempt_id"],
                checkpoint["execution"],
            ):
                raise ValueError("Agent success requires a publication from a verified worker")
        for baseline in {run.baseline for run in snapshots if run.baseline is not None}:
            GitRevisions(self.project_root).verify(baseline)
        for run in snapshots:
            # Replay historical publications under the authority used to produce them.
            ownership = approved_writer_ownership(run)
            if ownership is not None:
                run = replace(run, ownership=ownership)
            for stage in run.plan:
                record = run.stages[stage.id]
                if stage.kind == "agent" and record.status is StageStatus.SUCCEEDED:
                    verify_sealed_publication(run, stage, record.attempt_id, record.evidence, check_checkout=False)
                if "gate_negative" in record.evidence:
                    _verify_negative_gate(run, stage, record.evidence, check_checkout=False)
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
            authority = _fixed_plan(_loads(encoded_plan), _object(_loads(mapping)))
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
            raise RunStateError(f"Invalid supervised plan: {exc}") from exc
        run_id = uuid4().hex
        with self._database(create=True) as db:
            if authority.baseline is not None:
                GitRevisions(self.project_root).retain(run_id, authority.baseline)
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
    def _inspection_database(self, action: str) -> Iterator[sqlite3.Connection]:
        """Inspect committed state without opening the original store in SQLite."""
        for path, db in _LOCKED_CONNECTIONS.get():
            if path == self.database_path:
                yield db
                return
        try:
            with project_lock(self._directory, create=False) as project:
                sources = project.sources(self.database_path)
                if not sources:
                    raise RunStateError(f"Missing state database {self.database_path}")
                with private_copy(project, sources, self.database_path) as db:
                    self._validate_database(db)
                    yield db
                project.verify_sources(sources, self.database_path)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise RunStateError(f"Cannot inspect {action} in {self.database_path}: {exc}") from exc

    def inspect_retry(self, run_id: str) -> RetryEligibility:
        """Evaluate retry eligibility without opening the original store in SQLite."""
        with self._inspection_database("retry") as db:
            return _retry_eligibility(self._run(db, run_id), _project_holds(db, self.project_root))

    def inspect_remediation(
        self, run_id: str, *, changes_by_report: Mapping[str, Mapping[str, str]] | None = None,
        instructions: str = "",
    ) -> "RemediationEligibility":
        """Inspect a proposed correction using operator-supplied paths and operations per defect report."""
        from .remediation import inspect_remediation

        with self._inspection_database("remediation") as db:
            return inspect_remediation(self._run(db, run_id), _project_holds(db, self.project_root),
                                       changes_by_report, instructions)

    def authorize_retry(
        self, run_id: str, stage_id: str, *, predecessor: str, operator: str,
        request_key: str, token: str, instructions: str = "",
    ) -> RetryAuthorization:
        """Reserve one same-slot successor and return its durable receipt."""
        if not all(_nonblank(item) for item in (stage_id, predecessor, operator, request_key, token)) or not isinstance(
            instructions, str,
        ):
            raise RetryRefused("invalid_retry_request")
        with self._database() as db:
            run = self._run(db, run_id)
            intent = {"operator": operator, "request_key": request_key, "token": token, "instructions": instructions}
            for receipt in run.retry_authorizations:
                if (receipt.operator, receipt.request_key) == (operator, request_key):
                    if (receipt.stage_id, receipt.predecessor, receipt.token, receipt.instructions) != (
                        stage_id, predecessor, token, instructions,
                    ):
                        raise RetryRefused("conflicting_retry_request")
                    return receipt
            eligibility = _retry_eligibility(run, _project_holds(db, self.project_root), db=db)
            if eligibility.reason != "eligible":
                raise RetryRefused(eligibility.reason, eligibility.detail)
            if (eligibility.stage_id, eligibility.predecessor, eligibility.token) != (stage_id, predecessor, token):
                raise RetryRefused("stale_retry_token")
            with db:
                _append(db, run, RecordKind.RETRY, stage_id, attempt_id=predecessor, payload=intent)
                current = _verified_transition(db, run)
                assert current.pending_retry is not None
                return current.pending_retry.authorization

    def read_attempt_original(
        self, run_id: str, attempt_id: str, *, purpose: str, artifact: str, path: str,
    ) -> "AttemptOriginal":
        """Read an original by recorded artifact identity, without activating a binding."""
        with self._database() as db:
            run, stage_id, start = self._attempt_original(db, run_id, attempt_id)
            mapping = run.artifact_mapping.get(artifact)
            if purpose == "input":
                item = start["originals"].get(artifact)
                producer = start["links"].get(artifact)
            elif purpose == "output":
                row = db.execute(
                    "SELECT sequence, payload FROM history WHERE run_id = ? AND attempt_id = ? AND kind = ?",
                    (run_id, attempt_id, RecordKind.OUTCOME),
                ).fetchone()
                output = _loads(row["payload"]) if row is not None else {}
                item = output["evidence"]["artifacts"].get(artifact) if output.get("status") == "succeeded" else None
                producer = row["sequence"] if item is not None else None
            else:
                raise ArtifactError("Expected input or output original purpose")
            if item is None or item["kind"] != "files" or mapping is None or path not in mapping.get("paths", []):
                raise ArtifactError(f"No recorded {purpose} original for {artifact!r} at {path!r}")
            if purpose == "input" and producer is None:
                retained = attempt_artifacts.input_path(run.id, path, start["inputs"][artifact]["files"][path]).as_posix()
            else:
                [retained] = [raw for raw in item["files"] if attempt_artifacts.logical_output_path(raw) == path]
            digest = item["files"][retained]
            content = attempt_artifacts.verify_file(self.project_root, retained, digest)
            return AttemptOriginal(run_id, stage_id, attempt_id, purpose, artifact, producer, retained, digest, content)

    def read_attempt_source(self, run_id: str, attempt_id: str, path: str) -> bytes:
        """Read a regular source or test file from the attempt's pinned checkout."""
        with self._database() as db:
            _, _, start = self._attempt_original(db, run_id, attempt_id)
            if start["checkout"] is None:
                raise ArtifactError("Attempt has no retained source checkout")
            return GitRevisions(self.project_root).retained_file(run_id, start["checkout"], path)

    def _attempt_original(self, db: sqlite3.Connection, run_id: str, attempt_id: str) -> tuple:
        run = self._run(db, run_id)
        row = db.execute(
            "SELECT stage_id, payload FROM history WHERE run_id = ? AND attempt_id = ? AND kind = ?",
            (run_id, attempt_id, RecordKind.START),
        ).fetchone()
        if row is None:
            raise ArtifactError(f"No recorded attempt {attempt_id!r} in run {run_id!r}")
        return run, row["stage_id"], _loads(row["payload"])

    @contextmanager
    def execution(self, run_id: str) -> Iterator["RunExecution"]:
        """Hold the project lock while the caller checks and records one attempt."""
        with self._database() as db:
            run = self._run(db, run_id)
            if holds := _project_holds(db, self.project_root):
                attempt, owner = next(iter(holds.items()))
                raise InterruptedAttemptError(f"Project {self.project_root} has unresolved effects for "
                                              f"attempt {attempt} in run {owner}")
            if run.stopped:
                raise RunStateError(f"Run {run_id} is stopped")
            if run.iteration:
                raise RunStateError("Dispatch of remediation requires later lifecycle gates")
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
            negative = "gate_negative" in record.evidence
            if negative and stop_run:
                raise RunStateError("A verified negative Quality Gate can close only as product failure")
            status = StageStatus.STOPPED if stop_run else StageStatus.SUCCEEDED
            failure = FailureKind.TERMINAL if stop_run else None
            result = {}
            if negative:
                try:
                    _verify_gates(db, run, stage)
                    _verify_negative_gate(run, stage, record.evidence)
                except ArtifactError as exc:
                    raise RunStateError(f"Cannot recover {stage_id!r}: {exc}") from exc
                if evidence is not None and evidence != {"artifacts": {}}:
                    raise RunStateError("Negative Quality Gate recovery cannot activate artifacts")
                status = StageStatus.FAILED
                failure = FailureKind.PRODUCT
            elif not stop_run:
                try:
                    _verify_gates(db, run, stage)
                    agent = stage.kind == "agent"
                    checkpoint = record.evidence.get("artifact_publication" if agent else "gate_pass")
                    if agent and (checkpoint is None or stage.modifies_source or stage.id == "release"
                                  or not attempt_artifacts.verified_worker_effects(
                                      checkpoint["owner"], run.id, stage.id, attempt_id, checkpoint["execution"],
                                  )):
                        raise ValueError("Agent recovery requires verified completion and effect evidence")
                    trusted = _gate_pass(checkpoint, stage, attempt_id)
                    if evidence is not None and evidence != {"artifacts": trusted}:
                        raise ValueError("Recovery evidence differs from the recorded trusted gate pass")
                    result = {"artifacts": _verify_completion(
                        run, stage, attempt_id, record.evidence, _output_revisions(trusted), trusted,
                    )}
                    if agent:
                        result["execution"] = checkpoint["execution"]
                except ValueError as exc:
                    raise RunStateError(f"Cannot recover {stage_id!r}: {exc}") from exc
            with db:
                if stop_run and stage.kind == "agent":
                    _append(db, run, RecordKind.HOLD, stage_id, attempt_id=attempt_id,
                            payload={"reason": "External effects remain unverified after interruption"})
                _append(db, run, RecordKind.OUTCOME, stage_id, attempt_id=attempt_id, payload={
                    "status": status, "evidence": result, "resolution": resolution, "failure_kind": failure,
                })
                return _verified_transition(db, run, complete=True)

    def resolve_effects(
        self, run_id: str, stage_id: str, *, attempt_id: str, operation_id: str, operator: str,
    ) -> RunSnapshot:
        """Reconcile a finished attempt using only its saved operation evidence."""
        if not all(_nonblank(item) for item in (stage_id, attempt_id, operation_id, operator)):
            raise RunStateError("Resolution requires a stage, attempt, operation and operator")
        with self._database() as db:
            run = self._run(db, run_id)
            record = run.stages.get(stage_id)
            if (record is None or record.attempt_id != attempt_id
                    or record.status not in (StageStatus.FAILED, StageStatus.TIMED_OUT, StageStatus.STOPPED)):
                raise RunStateError("Resolution requires a matching finished attempt")
            if saved := record.evidence.get("effect_clearance"):
                if (saved["proof"]["operation"], saved["operator"]) == (operation_id, operator):
                    return run
                raise RunStateError("A different clearance already exists for this attempt")
            if attempt_id not in run.holds:
                raise RunStateError("Resolution requires a matching effect hold")
            try:
                proof = effect_evidence.clearance(attempt_id, record.evidence, operation_id)
                with db:
                    _append(db, run, RecordKind.CLEARANCE, stage_id, attempt_id=attempt_id, payload={
                        "operator": operator, "recorded_at": datetime.now(timezone.utc).isoformat(), "proof": proof,
                    })
                    return _verified_transition(db, run)
            except (ValueError, sqlite3.Error) as exc:
                raise RunStateError(f"Cannot resolve effects for attempt {attempt_id}: {exc}") from exc


@dataclass(frozen=True)
class AttemptOriginal:
    run_id: str
    stage_id: str
    attempt_id: str
    purpose: str
    artifact: str
    producer_sequence: int | None
    retained_path: str
    digest: str
    content: bytes


class RunExecution:
    """Record one attempt while the caller holds the project lock."""

    def __init__(self, db: sqlite3.Connection, snapshot: RunSnapshot):
        self._db = db
        self.snapshot = snapshot
        self._stage: PlannedStage | None = None
        self._attempt_id: str | None = None
        self.inputs: dict[str, ArtifactEvidence] = {}
        self.originals: dict[str, ArtifactEvidence] = {}
        self.output_paths: dict[str, tuple[Path, ...]] = {}
        self._evidence: dict[str, object] = {}
        self._finished = False
        self._workspace = None

    def start(self, stage_id: str) -> str:
        from .stage_evidence import prepare_outputs, resolve_inputs, retain_inputs

        if self._stage is not None or self._finished:
            raise RunStateError("This execution already started an attempt")
        stage = self.snapshot.require_next_stage(stage_id, StageStatus.PENDING)
        if stage.kind == "approval":
            raise RunStateError(f"Stage {stage_id!r} requires a human decision")
        self.verify_gates(stage)
        root = self.snapshot.project_root
        git = GitRevisions(root)
        retry = self.snapshot.pending_retry
        claim = None
        if retry is None:
            inputs = resolve_inputs(self.snapshot, stage, git)
            checkout = git.head() if os.path.lexists(root / ".git") else None
        else:
            if reason := _retry_refusal(self.snapshot, stage, retry.predecessor, reserved=True):
                raise RetryRefused(reason)
            try:
                inputs = _verify_retry_bindings(self.snapshot, stage, retry.predecessor)
            except ValueError as exc:
                raise RetryRefused("stale_retry_bindings", str(exc)) from exc
            checkout = retry.predecessor.evidence["checkout"]
            claim = retry.authorization.sequence
        attempt_id = uuid4().hex
        paths, destinations = prepare_outputs(self.snapshot, stage, inputs, attempt_id)
        if retry is None:
            originals = retain_inputs(self.snapshot, inputs)
            if checkout is not None:
                git.retain(self.snapshot.id, checkout)
            reused = _reused_originals(self.snapshot, stage)
        else:
            originals = {name: ArtifactEvidence(**item) for name, item in retry.predecessor.evidence["originals"].items()}
            reused = retry.predecessor.evidence["reused_originals"]
        evidence = {
            "inputs": {name: asdict(item) for name, item in inputs.items()},
            "originals": {name: asdict(item) for name, item in originals.items()},
            "starting_outputs": {name: dict.fromkeys(files) for name, files in destinations.items() if files},
            "links": _input_links(self.snapshot, stage), "checkout": checkout, "destinations": destinations,
            "reused_originals": reused,
        }
        for name, files in paths.items():
            for path in files:
                relative = path.relative_to(root)
                attempt_artifacts.inspect_path(root, relative.as_posix(), internal=True, fresh=True)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if name in reused:
                    original = path.relative_to(root / attempt_artifacts.attempt_directory(self.snapshot.id, attempt_id)
                                                / "staging").as_posix()
                    publish_new_file(root, relative, attempt_artifacts.verify_file(root, original, reused[name][original]))
        with self._db:
            _append(self._db, self.snapshot, RecordKind.START, stage_id, attempt_id=attempt_id, payload={
                **evidence, "claim": claim,
            })
            _verified_transition(self._db, self.snapshot)
        self._stage = stage
        self._attempt_id = attempt_id
        self.inputs = inputs
        self.originals = originals
        self.output_paths = paths
        self._evidence = evidence
        return attempt_id

    def verify_gates(self, stage: PlannedStage | None) -> None:
        _verify_gates(self._db, self.snapshot, stage)

    @property
    def has_publication(self) -> bool:
        return bool(self._evidence.keys() & {"gate_pass", "artifact_publication"})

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
    ) -> dict[str, object]:
        """Record or reconcile a decision under the project lock."""
        from .approval_evidence import receipt_content, receipt_outputs
        from .stage_evidence import retain_inputs, verify_original_index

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
        decision: dict[str, object] = {
            "decision": "approve" if approved else "reject",
            "operator": operator,
            "review_id": review_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        if review.ownership is not None:
            decision["ownership"] = review.ownership
        record = run.stages[stage_id]
        pending = record.evidence.get("pending_approval")
        if pending is not None and (
            not approved or pending["approval"]["operator"] != operator or pending["approval"]["review_id"] != review_id
        ):
            raise RunStateError(f"Approval {stage_id!r} has a pending decision. Use its original action and review ID")

        artifacts = {}
        receipt_id = pending["receipt_id"] if pending is not None else uuid4().hex
        originals = {name: asdict(item) for name, item in retain_inputs(run, review.inputs).items()}
        if approved:
            content = receipt_content(run.id, stage_id, review_id, inputs, operator, review.ownership)
            paths, artifacts = receipt_outputs(run, stage, receipt_id, content, fresh=pending is None)
            if pending is None:
                pending = {"approval": decision, "inputs": inputs, "artifacts": artifacts, "receipt": content,
                           "receipt_id": receipt_id, "originals": originals}
                with self._db:
                    _append(self._db, run, RecordKind.APPROVAL_PENDING, stage_id, payload={
                        "evidence": pending, "links": _input_links(run, stage),
                    })
                    _verified_transition(self._db, run)
                run.stages[stage_id] = replace(record, evidence={**record.evidence, "pending_approval": pending})
            elif (pending["inputs"], pending["artifacts"], pending["receipt"], pending["originals"]) != (
                inputs, artifacts, content, originals,
            ):
                raise ArtifactError(f"Approval {stage_id!r} pending evidence or receipt paths have changed")
            decision = pending["approval"]
            for files in paths.values():
                for path in files:
                    if not os.path.lexists(path):
                        publish_new_file(run.project_root, path.relative_to(run.project_root), pending["receipt"].encode())
            if self.review_approval(stage).review_id != review_id:
                raise ArtifactError(f"Approval {stage_id!r} review changed during publication")
            require_untracked_artifact_storage(run.project_root)
            verify_original_index(run, artifacts)
            verify_original_index(run, originals)

        with self._db:
            _append(self._db, run, RecordKind.APPROVAL, stage_id, payload={
                "evidence": {"approval": decision, "inputs": inputs, "artifacts": artifacts,
                             "receipt_id": receipt_id, "originals": originals},
                "links": _input_links(run, stage),
            })
            _verified_transition(self._db, run, complete=True)
        self._finished = True
        return decision

    def _record_gate_pass(
        self, revisions: Mapping[str, str], published: Mapping[str, ArtifactEvidence] | None = None,
    ) -> None:
        stage = self._stage
        if stage is None or stage.kind != "deterministic_gate" or self._finished or "gate_pass" in self._evidence:
            raise RunStateError("This execution has no unrecorded deterministic gate result")
        self._seal(RecordKind.GATE_PASS, revisions, None, published or {})

    @property
    def has_negative_gate(self) -> bool:
        return "gate_negative" in self._evidence

    def _record_gate_negative(self) -> None:
        stage = self._stage
        if (stage is None or stage.id != "quality-gate" or stage.kind != "deterministic_gate"
                or self._finished or self.has_negative_gate):
            raise RunStateError("This execution has no unrecorded Quality Gate verdict")
        self.verify_gates(stage)
        _verify_negative_gate(self.snapshot, stage, self._evidence)
        self._write_checkpoint(RecordKind.GATE_NEGATIVE, {
            "version": GATE_PASS_VERSION, "inputs": self._evidence["inputs"], "links": self._evidence["links"],
        })

    def _dispatch_agent(self, adapter, request: ExecutionRequest):
        stage, attempt = self._stage, self._attempt_id
        worker = attempt_artifacts.admitted_worker_identity(adapter)
        if (stage is None or stage.kind != "agent" or attempt is None or self._finished
                or not worker or "dispatch" in self._evidence
                or (self._workspace is not None and worker != self._workspace.profile)):
            raise RunStateError("Restricted worker qualification is required")
        acquisition = agent_acquisition(stage)
        if acquisition == "workspace" and self._workspace is None:
            raise RunStateError("Restricted worker dispatch requires a prepared workspace handoff")
        if retry := self.snapshot.pending_retry:
            self.verify_gates(stage)
            try:
                _verify_retry_bindings(self.snapshot, stage, retry.predecessor)
            except ValueError as exc:
                raise RetryRefused("stale_retry_bindings", str(exc)) from exc
        self._write_checkpoint(RecordKind.DISPATCH, {
            "operation": attempt, "worker": worker, "acquisition": acquisition,
            "workspace": self._workspace.dispatch_identity() if self._workspace is not None else None,
        })
        from .opencode import OpenCodeAdapter

        self._begin_phase(Phase.WORKER_COMPLETION)
        if type(adapter) is OpenCodeAdapter:
            result = adapter._execute_with_phases(
                request, begin=self._begin_phase, observe=self._observe_phase, worker=worker,
            )
        else:
            result = adapter.execute(request)
        observed = execution_evidence(result)
        if result.status is not ExecutionStatus.SUCCESS:
            self._observe_phase(Phase.WORKER_COMPLETION, effect_evidence.completion_failure_fact(self._phases),
                                observed)
        self._execution_result = observed
        return result

    @property
    def _phases(self) -> dict:
        return self._evidence.get("phases", {})

    def _begin_phase(self, phase: Phase) -> None:
        start = effect_evidence.intent(
            self.snapshot.id, self._stage.id, self.snapshot.iteration, self._attempt_id, phase,
        )
        self._record_phase(RecordKind.PHASE_INTENT, start)

    def _observe_phase(self, phase: Phase, fact: Fact, execution: Mapping | None = None) -> None:
        verifier = (self._evidence["dispatch"]["worker"]
                    if fact in {Fact.RESTRICTED_RETURN, Fact.VERIFIED_COMPLETION} else "runner-v1")
        observation = effect_evidence.observation(
            self._phases[phase]["intent"], fact, verifier,
            effect_evidence.digest(execution) if phase is Phase.WORKER_COMPLETION and execution is not None else None,
        )
        self._record_phase(RecordKind.EFFECT_OBSERVATION, observation, execution=execution)

    def _record_phase(self, kind: RecordKind, payload: dict, *, execution: Mapping | None = None) -> None:
        try:
            phases = effect_evidence.apply_record(
                self._phases, payload, observed=kind is RecordKind.EFFECT_OBSERVATION,
                binding=(self.snapshot.id, self._stage.id, self.snapshot.iteration, self._attempt_id),
                dispatch=self._evidence["dispatch"],
            )
            if execution is not None:
                effect_evidence.validate_attempt_result(phases, execution, inputs=self._evidence["inputs"])
            self._write_checkpoint(kind, payload)
        except (RunStateError, ValueError) as exc:
            raise PhaseJournalError(str(exc)) from exc
        self._evidence["phases"] = phases

    def _prepare_workspace_handoff(self, profile: str, inputs: Mapping[str, bytes]):
        from .trusted_import import prepare

        stage, attempt = self._stage, self._attempt_id
        if (stage is None or stage.kind != "agent" or stage.output_contract == REVIEW_RESPONSE or attempt is None
                or self._finished or self._workspace is not None or "dispatch" in self._evidence):
            raise ArtifactError("This attempt cannot reserve a restricted workspace handoff")
        self._workspace, verified = prepare(self.snapshot, stage, attempt, self._evidence, profile, inputs)
        return self._workspace, verified

    def _seal_agent(self, worker: "RestrictedWorker | None" = None) -> None:
        from .reviewer import MalformedReviewResponse, publish_review_response

        stage, attempt = self._stage, self._attempt_id
        observed = getattr(self, "_execution_result", None)
        dispatch = self._evidence.get("dispatch")
        if (stage is None or attempt is None or self._finished or observed is None
                or observed["status"] != ExecutionStatus.SUCCESS or dispatch is None
                or "artifact_publication" in self._evidence
                or not effect_evidence.invocations_verified(self._phases)
                or not attempt_artifacts.verified_worker_effects(
                    dispatch["worker"], self.snapshot.id, stage.id, attempt, observed,
                )):
            raise ArtifactError("Agent completion requires attributable execution and verified worker effects")
        if Phase.PUBLICATION in self._phases:
            raise ArtifactError("A fresh publication attempt is required after a recorded publication intent")
        if "observation" not in self._phases[Phase.WORKER_COMPLETION]:
            self._observe_phase(Phase.WORKER_COMPLETION, Fact.VERIFIED_COMPLETION, observed)
        handoff = None
        try:
            if dispatch["acquisition"] == "workspace":
                from .restricted_worker import RestrictedWorker
                from .trusted_import import import_outputs

                completed = worker.completed_handoff if type(worker) is RestrictedWorker else None
                if completed is None or self._workspace is None or completed.handoff is not self._workspace:
                    raise ArtifactError("Attempt requires a completed, runner-owned workspace handoff")
                claims, handoff = import_outputs(
                    self.snapshot, stage, attempt, self._evidence, self._workspace, self.output_paths,
                    expected_capture=completed.capture_digest,
                    before_write=lambda: self._begin_phase(Phase.PUBLICATION),
                )
            else:
                self._begin_phase(Phase.PUBLICATION)
                claims = publish_review_response(
                    self.snapshot, stage, attempt, cast(str, observed["text"]), self.inputs, self.output_paths,
                )
            self._seal(RecordKind.PUBLICATION, {}, observed, claims, handoff=handoff)
        except MalformedReviewResponse:
            self._observe_phase(Phase.PUBLICATION, Fact.MALFORMED_REVIEW, observed)
            raise
        except (ArtifactError, OSError):
            if Phase.PUBLICATION in self._phases:
                self._observe_phase(Phase.PUBLICATION, Fact.PUBLICATION_FAILED)
            raise

    def _seal(self, kind: RecordKind, revisions: Mapping[str, str], execution: object,
              claims: Mapping[str, ArtifactEvidence], *, handoff: Mapping | None = None) -> None:
        from .stage_evidence import publish_outputs, resolve_inputs, verify_original_index

        stage, attempt = self._stage, self._attempt_id
        assert stage is not None and attempt is not None
        run = self.snapshot
        self.verify_gates(stage)
        git = GitRevisions(run.project_root)
        if resolve_inputs(run, stage, git) != self.inputs:
            raise ArtifactError(f"Inputs for {stage.id!r} changed after the attempt started")
        verify_original_index(run, self._evidence["originals"])
        outputs = publish_outputs(run, stage, attempt, self._evidence, revisions, claims)
        seal = publication_manifest(run, stage, attempt, self._evidence, outputs, execution, handoff=handoff)
        _verify_completion(run, stage, attempt, {**self._evidence, kind.value: seal}, revisions, outputs)
        self._write_checkpoint(kind, seal)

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
        if stage.kind == "agent":
            observed = getattr(self, "_execution_result", None)
            if saved.get("execution") != observed:
                raise RunStateError("Outcome differs from the observed adapter result")
            if observed is not None and "observation" not in self._phases[Phase.WORKER_COMPLETION]:
                self._observe_phase(Phase.WORKER_COMPLETION, Fact.ADAPTER_RESULT, observed)
        if self.has_negative_gate:
            if status is not StageStatus.FAILED:
                raise ArtifactError("A negative Quality Gate can close only as product failure")
            self.verify_gates(stage)
            _verify_negative_gate(self.snapshot, stage, self._evidence)
        if status is StageStatus.SUCCEEDED:
            assert self._attempt_id is not None
            self.verify_gates(stage)
            checkpoint = self._evidence.get("gate_pass" if stage.kind == "deterministic_gate" else "artifact_publication")
            if stage.kind == "agent" and (
                checkpoint is None or saved.get("execution") != checkpoint["execution"]
                or not attempt_artifacts.verified_worker_effects(
                    checkpoint["owner"], self.snapshot.id, stage.id, self._attempt_id, checkpoint["execution"],
                )
            ):
                raise ArtifactError("Agent completion requires a sealed publication and verified worker effects")
            try:
                claimed = _gate_pass(checkpoint, stage, self._attempt_id)
            except ValueError as exc:
                raise ArtifactError(str(exc)) from exc
            saved["artifacts"] = _verify_completion(
                self.snapshot, stage, self._attempt_id, self._evidence, _output_revisions(claimed), claimed,
            )
        self._write_outcome(status, saved)
        self._finished = True

    def _write_checkpoint(self, kind: RecordKind, payload: Mapping[str, object]) -> None:
        assert self._stage is not None and self._attempt_id is not None
        try:
            with self._db:
                if kind is RecordKind.PUBLICATION:
                    observation = effect_evidence.observation(
                        self._phases[Phase.PUBLICATION]["intent"], Fact.PUBLICATION_SEALED,
                        "runner-v1", effect_evidence.digest(payload),
                    )
                    _append(self._db, self.snapshot, RecordKind.EFFECT_OBSERVATION, self._stage.id,
                            attempt_id=self._attempt_id, payload=observation)
                _append(self._db, self.snapshot, kind, self._stage.id, attempt_id=self._attempt_id, payload=payload)
                _verified_transition(self._db, self.snapshot)
        except (sqlite3.Error, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise RunStateError(f"Cannot write attempt checkpoint for run {self.snapshot.id}: {exc}") from exc
        if kind not in {RecordKind.PHASE_INTENT, RecordKind.EFFECT_OBSERVATION}:
            key = "dispatch" if kind is RecordKind.DISPATCH else kind.value
            self._evidence[key] = dict(payload)

    def _write_outcome(self, status: StageStatus, evidence: Mapping[str, object]) -> None:
        stage, attempt_id = self._stage, self._attempt_id
        assert stage is not None and attempt_id is not None
        failure = None
        if status is not StageStatus.SUCCEEDED:
            if stage.kind == "agent":
                failure = effect_evidence.failure_kind(self._phases, evidence)
            else:
                failure = FailureKind.PRODUCT if self.has_negative_gate else FailureKind.TERMINAL
        try:
            with self._db:
                if (stage.kind == "agent" and status is not StageStatus.SUCCEEDED
                        and not effect_evidence.all_effects_known(self._phases)):
                    _append(self._db, self.snapshot, RecordKind.HOLD, stage.id, attempt_id=attempt_id,
                            payload={"reason": "External effects remain unverified after failure"})
                _append(self._db, self.snapshot, RecordKind.OUTCOME, stage.id, attempt_id=attempt_id, payload={
                    "status": status, "evidence": evidence, "resolution": None,
                    "failure_kind": failure,
                })
                _verified_transition(self._db, self.snapshot, complete=True)
        except (sqlite3.Error, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise RunStateError(f"Cannot write attempt outcome for run {self.snapshot.id}: {exc}") from exc

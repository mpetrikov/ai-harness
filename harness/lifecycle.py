"""Typed lifecycle records and deterministic replay of saved authority."""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from sqlite3 import Row

from .attempt_artifacts import canonical_path, input_path, logical_output_path, output_paths, receipt_directory
from .execution import ExecutionStatus, validate_execution_evidence
from .plan_authority import PlanAuthority, PlannedStage
from .project_state import RunStateError
from .workflow import REVIEW_RESPONSE

GATE_PASS_VERSION = 2
_APPROVAL_FIELDS = {"approval", "pending_approval", "approval_history", "approval_invalidation"}


def agent_acquisition(stage: PlannedStage) -> str:
    return "controlled-review" if stage.output_contract == REVIEW_RESPONSE else "workspace"


class RecordKind(StrEnum):
    START = "attempt_started"
    GATE_PASS = "gate_pass"
    GATE_NEGATIVE = "gate_negative"
    DISPATCH = "worker_dispatch"
    PUBLICATION = "artifact_publication"
    OUTCOME = "attempt_outcome"
    HOLD = "effect_hold"
    APPROVAL_PENDING = "approval_pending"
    APPROVAL = "approval_decided"
    APPROVAL_INVALIDATED = "approval_invalidated"
    GATE_INVALIDATED = "gate_invalidated"
    COMPLETE = "run_completed"
    RETRY = "retry_authorized"
    REMEDIATION = "remediation_authorized"


class StageStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"
    REJECTED = "rejected"


@dataclass(frozen=True)
class StageRecord:
    status: StageStatus
    attempt_id: str | None
    evidence: dict[str, object]
    resolution: dict[str, object] | None = None
    started_order: int | None = None


@dataclass(frozen=True)
class RunSnapshot:
    id: str
    project_root: Path
    plan: tuple[PlannedStage, ...]
    skipped: tuple[str, ...]
    artifact_mapping: dict[str, object]
    change_refs: tuple[str, ...]
    stages: dict[str, StageRecord]
    stopped: bool
    workflow_contract: str
    scope: tuple[str, ...]
    baseline: str | None
    ownership: dict
    policy: dict
    iteration: int
    holds: tuple[str, ...]
    approval_uses: tuple[str, ...]
    producer_records: dict[str, int]
    complete: bool
    authorized_retries: int

    def next_stage(self) -> PlannedStage | None:
        return next((stage for stage in self.plan if self.stages[stage.id].status is not StageStatus.SUCCEEDED), None)

    def require_next_stage(self, stage_id: str, status: StageStatus) -> PlannedStage:
        stage = self.next_stage()
        if stage is None or stage.id != stage_id or self.stages[stage_id].status is not status:
            raise RunStateError(f"Stage {stage_id!r} is not {status} and next in run {self.id}")
        return stage

    def prerequisites(self, stage: PlannedStage | None) -> tuple[PlannedStage, ...]:
        if stage is None:
            return self.plan
        required = set(stage.dependencies)
        prerequisites = []
        for item in reversed(self.plan):
            if item.id in required:
                prerequisites.append(item)
                required.update(item.dependencies)
        return tuple(reversed(prerequisites))


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError("expected a list of nonblank strings")
    return tuple(value)


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dumps(value: object) -> str:
    return json.dumps(value, allow_nan=False)


def _loads(value: str) -> object:
    def unique(items: list[tuple[str, object]]) -> dict:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate JSON field")
        return result

    decoded = json.loads(value, object_pairs_hook=unique)
    _dumps(decoded)  # Reject nonfinite numbers accepted by the standard decoder.
    return decoded


def _valid_file_records(files: object, *, allow_missing: bool = False) -> bool:
    return isinstance(files, dict) and bool(files) and all(
        isinstance(path, str) and canonical_path(path, internal=True)
        and (allow_missing and digest is None or isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest))
        for path, digest in files.items()
    )


def _validate_artifact_records(value: object, names: tuple[str, ...]) -> dict[str, object]:
    records = _object(value)
    if records.keys() != set(names):
        raise ValueError("Artifact evidence must match the stage's declared artifacts")
    for name, raw in records.items():
        artifact = _object(raw)
        kind, files, revision = artifact.get("kind"), artifact.get("files"), artifact.get("revision")
        if set(artifact) == {"kind", "files", "revision"}:
            if kind == "revision" and files is None and isinstance(revision, str):
                if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
                    continue
            if kind == "files" and revision is None and _valid_file_records(files):
                continue
        raise ValueError(f"Invalid evidence for artifact {name!r}")
    return records


def _validate_approval_evidence(run_id: str, stage: PlannedStage, evidence: dict, decision: str) -> None:
    from .approval_evidence import receipt_content, review_id

    inputs = _validate_artifact_records(evidence["inputs"], stage.required_artifacts)
    approval = _shape(evidence["approval"], "decision", "operator", "recorded_at", "review_id")
    if (
        approval.get("decision") != decision
        or not _nonblank(approval.get("operator"))
        or not isinstance(approval.get("recorded_at"), str)
        or datetime.fromisoformat(approval["recorded_at"]).tzinfo is None
        or approval.get("review_id") != review_id(run_id, stage.id, inputs)
    ):
        raise ValueError("invalid approval decision")
    artifacts = _validate_artifact_records(evidence["artifacts"], stage.outputs if decision == "approve" else ())
    if artifacts:
        directory = receipt_directory(run_id, evidence["receipt_id"])
        if any(not Path(path).is_relative_to(directory)
               for item in artifacts.values() for path in item["files"]):
            raise ValueError("receipt evidence differs from its reserved directory")
        content = receipt_content(run_id, stage.id, approval["review_id"], inputs, approval["operator"])
        digest = sha256(content.encode()).hexdigest()
        if any(artifact["kind"] != "files" or set(artifact["files"].values()) != {digest}
               for artifact in artifacts.values()):
            raise ValueError("approval receipt evidence differs from its decision")
    if "approval_invalidation" in evidence:
        invalidation = _object(evidence["approval_invalidation"])
        if (
            decision != "approve" or invalidation.get("review_id") != approval["review_id"]
            or not isinstance(invalidation.get("reason"), str) or not invalidation["reason"]
            or not _nonblank(invalidation.get("operator"))
            or not isinstance(invalidation.get("recorded_at"), str)
            or datetime.fromisoformat(invalidation["recorded_at"]).tzinfo is None
        ):
            raise ValueError("invalid approval invalidation")


def _validate_approval_record(run_id: str, stage: PlannedStage, record: StageRecord) -> None:
    from .approval_evidence import receipt_content

    saved = record.evidence
    if record.attempt_id is not None or record.resolution is not None:
        raise ValueError("approval stage has agent attempt data")
    if record.status is StageStatus.PENDING:
        if record.started_order is not None or saved.keys() - {"pending_approval"}:
            raise ValueError("pending approval has an effective decision")
    elif record.status in (StageStatus.SUCCEEDED, StageStatus.REJECTED):
        _validate_approval_evidence(run_id, stage, saved, "approve" if record.status is StageStatus.SUCCEEDED else "reject")
        history = saved.get("approval_history", [])
        if not isinstance(history, list):
            raise ValueError("invalid approval history")
        for prior in history:
            _validate_approval_evidence(run_id, stage, _object(prior), "approve")
    else:
        raise ValueError("invalid approval stage status")
    if "pending_approval" in saved:
        pending = _object(saved["pending_approval"])
        if record.status is StageStatus.REJECTED or set(pending) != {
            "approval", "inputs", "artifacts", "receipt", "receipt_id", "originals",
        }:
            raise ValueError("invalid pending approval")
        _validate_approval_evidence(run_id, stage, pending, "approve")
        approval = pending["approval"]
        receipt = receipt_content(run_id, stage.id, approval["review_id"], pending["inputs"], approval["operator"])
        if pending["receipt"] != receipt:
            raise ValueError("pending approval receipt differs from its decision")


def _gate_pass(
    value: object, stage: PlannedStage, attempt_id: str | None,
) -> dict[str, object]:
    if value is None:
        raise ValueError("No trusted passing result was recorded for this attempt")
    result = _object(value)
    if (result.keys() - {"handoff"} != {"attempt_id", "artifacts", "version", "run_id", "stage_id", "iteration", "operation",
                         "inputs", "originals", "links", "checkout", "destinations", "owner", "execution", "outcome",
                         "reused_originals"}
            or type(result["version"]) is not int or result["version"] != GATE_PASS_VERSION
            or type(result["iteration"]) is not int):
        raise ValueError("Unsupported gate pass evidence format")
    if not attempt_id or result["attempt_id"] != attempt_id:
        raise ValueError("Gate pass does not match the recorded attempt")
    requires_handoff = stage.kind == "agent" and agent_acquisition(stage) == "workspace"
    if ("handoff" in result) != requires_handoff:
        raise ValueError("Publication differs from the required output acquisition method")
    if requires_handoff:
        handoff = _object(result["handoff"])
        if (handoff.keys() != {"capture", "source_delta"} or not isinstance(handoff["capture"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", handoff["capture"])):
            raise ValueError("Invalid sealed workspace handoff identity")
        delta = _object(handoff["source_delta"])
        if (delta and not stage.modifies_source) or any(op not in ("add", "edit", "delete") for op in delta.values()):
            raise ValueError("Invalid sealed workspace source delta")
    return _validate_artifact_records(result["artifacts"], stage.outputs)


def publication_manifest(run: RunSnapshot, stage: PlannedStage, attempt_id: str, start: Mapping,
                         outputs: dict, execution: object, *, handoff: Mapping | None = None) -> dict:
    dispatch = start.get("dispatch")
    if (handoff is not None) != (dispatch is not None and dispatch["acquisition"] == "workspace"):
        raise ValueError("Publication differs from the dispatched output acquisition method")
    return {
        "version": GATE_PASS_VERSION, "run_id": run.id, "stage_id": stage.id, "attempt_id": attempt_id,
        "iteration": run.iteration, "operation": attempt_id, "outcome": "succeeded",
        "owner": dispatch["worker"] if dispatch else "runner",
        "artifacts": outputs, "execution": execution,
        **({"handoff": dict(handoff)} if handoff is not None else {}),
        **{key: start[key] for key in ("inputs", "originals", "links", "checkout", "destinations", "reused_originals")},
    }


def _validate_originals(run: RunSnapshot, stage: PlannedStage, payload: dict) -> None:
    originals = _validate_artifact_records(payload["originals"], stage.required_artifacts)
    for name, item in payload["inputs"].items():
        expected = item
        if item["kind"] == "files" and payload["links"][name] is None:
            expected = {**item, "files": {
                input_path(run.id, path, digest).as_posix(): digest for path, digest in item["files"].items()
            }}
            if set(item["files"]) != set(run.artifact_mapping[name]["paths"]):
                raise ValueError(f"external input {name!r} differs from the fixed binding")
        if originals[name] != expected:
            raise ValueError(f"invalid original binding for {name!r}")


def _validate_outcome(
    stage: PlannedStage, status: StageStatus, evidence: Mapping[str, object],
) -> None:
    if "diagnostics" in evidence and not isinstance(evidence["diagnostics"], str):
        raise ValueError("Attempt diagnostics must be text")
    if evidence.keys() & _APPROVAL_FIELDS:
        raise ValueError("An execution attempt cannot record approval evidence")
    if status is not StageStatus.SUCCEEDED and "artifacts" in evidence:
        raise ValueError("Only a successful attempt can record completed artifacts")
    has_execution = "execution" in evidence
    if stage.kind == "deterministic_gate" and (has_execution or status is StageStatus.TIMED_OUT):
        raise ValueError("A deterministic gate cannot record an adapter outcome")
    completion_error = evidence.get("completion_error")
    if "completion_error" in evidence and (
        not isinstance(completion_error, str) or not completion_error.strip()
        or not has_execution or status is not StageStatus.FAILED
    ):
        raise ValueError("Invalid completion failure evidence")
    if not has_execution:
        if stage.kind == "agent" and status is StageStatus.SUCCEEDED:
            raise ValueError("Agent success requires attributable execution evidence")
        return
    execution_status = validate_execution_evidence(evidence["execution"])
    expected = {
        ExecutionStatus.SUCCESS: StageStatus.SUCCEEDED,
        ExecutionStatus.TIMEOUT: StageStatus.TIMED_OUT,
    }.get(execution_status, StageStatus.FAILED)
    if execution_status is ExecutionStatus.SUCCESS and status is StageStatus.FAILED and completion_error:
        return
    if status is not expected or completion_error is not None:
        raise ValueError("Stage status conflicts with the recorded execution outcome")


def _shape(value: object, *fields: str) -> dict:
    result = _object(value)
    if result.keys() != set(fields):
        raise ValueError(f"invalid record fields, expected {', '.join(fields)}")
    return result


def _recorded_at(value: object) -> bool:
    return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None


def _input_links(run: RunSnapshot, stage: PlannedStage) -> dict[str, int | None]:
    producers = {name: item.id for item in run.plan for name in item.outputs}
    return {name: run.producer_records[producers[name]] if name in producers else None
            for name in stage.required_artifacts}


def _validate_inputs(run: RunSnapshot, stage: PlannedStage, payload: dict) -> None:
    inputs = _validate_artifact_records(payload["inputs"], stage.required_artifacts)
    links = _object(payload["links"])
    if any(value is not None and type(value) is not int for value in links.values()) or links != _input_links(run, stage):
        raise ValueError(f"invalid input producer links for {stage.id}")
    producers = {name: item.id for item in run.plan for name in item.outputs}
    for name, item in inputs.items():
        if item["kind"] != run.artifact_mapping[name]["kind"]:
            raise ValueError(f"input {name!r} differs from its fixed binding kind")
        if name in producers:
            if item != run.stages[producers[name]].evidence["artifacts"][name]:
                raise ValueError(f"input {name!r} differs from its recorded producer")
        elif name == "source-baseline" and run.baseline is not None:
            if item["revision"] != run.baseline:
                raise ValueError("input differs from the original source baseline")


def _check_prerequisites(run: RunSnapshot, stage: PlannedStage) -> None:
    for prior in run.prerequisites(stage):
        state = run.stages[prior.id]
        if state.status is not StageStatus.SUCCEEDED or state.evidence.keys() & {
            "pending_approval", "approval_invalidation", "gate_invalidation",
        }:
            raise ValueError(f"stage {stage.id!r} lacks current prerequisite {prior.id!r}")


def _validate_output_bindings(run: RunSnapshot, outputs: dict, starting: dict, *, source: str) -> None:
    for name, item in outputs.items():
        if item["kind"] != run.artifact_mapping[name]["kind"]:
            raise ValueError(f"{source} differs from the fixed output binding kinds")
        if item["kind"] == "files" and item["files"].keys() != starting[name].keys():
            raise ValueError(f"{source} output paths differ from the attempt start for {name!r}")


def _replay(
    run_id: str, root: Path, authority: PlanAuthority, mapping: dict, refs: tuple[str, ...], records: Iterable[Row],
) -> RunSnapshot:
    """Replay the saved contract with one slot, one open attempt and no persisted projection."""
    stages = {stage.id: StageRecord(StageStatus.PENDING, None, {}) for stage in authority.stages}
    by_id = {stage.id: stage for stage in authority.stages}
    approval_uses: set[str] = set()
    used_attempts: set[str] = set()
    retry_slots: set[tuple[int, str]] = set()
    receipt_ids: set[str] = set()
    holds: set[str] = set()
    run = RunSnapshot(run_id, root, authority.stages, authority.skipped, mapping, refs, stages, False,
                      authority.contract, authority.scope, authority.baseline, authority.ownership, authority.policy,
                      0, (), (), {}, False, 0)
    open_attempt = None
    claim = None
    terminal = False
    failure_kind = None

    for sequence, row in enumerate(records, 1):
        if row["sequence"] != sequence:
            raise ValueError("non-contiguous execution history")
        kind = RecordKind(row["kind"])
        stage_id, attempt_id = row["stage_id"], row["attempt_id"]
        payload = _object(_loads(row["payload"]))
        if row["iteration"] != run.iteration:
            raise ValueError("foreign or future iteration in execution history")
        if kind is RecordKind.COMPLETE:
            if stage_id is not None or attempt_id is not None or payload or terminal or open_attempt or claim or holds:
                raise ValueError("invalid completion record")
            if any(
                item.status is not StageStatus.SUCCEEDED or item.evidence.keys() & {
                    "pending_approval", "approval_invalidation", "gate_invalidation",
                } for item in stages.values()
            ):
                raise ValueError("cannot complete a run with pending or failed work")
            run = replace(run, complete=True)
            terminal = True
            continue
        stage = by_id.get(stage_id)
        if stage is None:
            raise ValueError(f"foreign stage in execution history: {stage_id!r}")
        record = stages[stage_id]
        if kind in (RecordKind.APPROVAL_INVALIDATED, RecordKind.GATE_INVALIDATED):
            approval = kind is RecordKind.APPROVAL_INVALIDATED
            if (attempt_id is not None or record.status is not StageStatus.SUCCEEDED
                    or stage.kind != ("approval" if approval else "deterministic_gate")):
                raise ValueError("invalidation does not identify a successful decision")
            key = "approval_invalidation" if approval else "gate_invalidation"
            fields = ("reason", "recorded_at", "review_id", "operator") if approval else ("reason", "recorded_at")
            _shape(payload, *fields)
            if key in record.evidence or not _nonblank(payload["reason"]) or not _recorded_at(payload["recorded_at"]):
                raise ValueError("invalid or repeated evidence invalidation")
            updated = replace(record, evidence={**record.evidence, key: payload})
            if approval:
                _validate_approval_record(run_id, stage, updated)
            stages[stage_id] = updated
            continue

        if kind in (RecordKind.RETRY, RecordKind.REMEDIATION):
            if (not terminal or run.complete or run.stopped or holds or open_attempt or claim
                    or record.attempt_id != attempt_id or attempt_id is None or run.next_stage() != stage):
                raise ValueError("authorization has no eligible predecessor")
            if kind is RecordKind.RETRY:
                _shape(payload)
                slot = (run.iteration, stage_id)
                if (failure_kind != "technical" or record.status not in (StageStatus.FAILED, StageStatus.TIMED_OUT)
                        or slot in retry_slots or run.authorized_retries >= run.policy["technical_per_run"]):
                    raise ValueError("illegal retry predecessor or allowance")
                retry_slots.add(slot)
                run = replace(run, authorized_retries=len(retry_slots))
                target = stage_id
            else:
                _shape(payload, "target", "child")
                target = payload["target"]
                if (failure_kind != "product" or stage_id != "quality-gate"
                        or type(payload["child"]) is not int or payload["child"] != run.iteration + 1
                        or payload["child"] > run.policy["remediation_iterations"]
                        or not isinstance(target, str) or target not in run.policy["routes"]):
                    raise ValueError("invalid remediation target or linear iteration")
                run = replace(run, iteration=payload["child"])
                for affected in run.policy["routes"][target]["recheck"]:
                    stages[affected] = StageRecord(StageStatus.PENDING, None, {})
                    run.producer_records.pop(affected, None)
            stages[target] = StageRecord(StageStatus.PENDING, None, {})
            run.producer_records.pop(target, None)
            claim = (target, sequence)
            terminal = False
            continue

        if terminal:
            raise ValueError(f"execution record after terminal outcome: {stage_id!r}")

        if kind is RecordKind.START:
            _shape(payload, "inputs", "originals", "links", "starting_outputs", "checkout", "destinations", "claim",
                   "reused_originals")
            if (not _nonblank(attempt_id) or attempt_id in used_attempts or open_attempt is not None or holds
                    or stage.kind == "approval" or run.next_stage() != stage or record.status is not StageStatus.PENDING):
                raise ValueError(f"invalid execution order or overlapping attempt for {stage_id!r}")
            requested = payload["claim"]
            if ((claim is None and requested is not None) or
                    (claim is not None and (type(requested) is not int or claim != (stage_id, requested)))):
                raise ValueError("invalid or repeated authorization claim")
            _check_prerequisites(run, stage)
            _validate_inputs(run, stage, payload)
            _validate_originals(run, stage, payload)
            checkout = payload["checkout"]
            if (checkout is None and run.baseline is not None) or (checkout is not None and (
                not isinstance(checkout, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", checkout)
            )):
                raise ValueError("invalid attempt checkout identity")
            for name, item in payload["inputs"].items():
                if payload["links"][name] is not None and item["kind"] == "revision" and item["revision"] != checkout:
                    raise ValueError("attempt checkout differs from its input producer revision")
            destinations = output_paths(run.id, attempt_id, run.artifact_mapping, stage.outputs)
            if payload["destinations"] != destinations:
                raise ValueError("attempt destinations differ from the fixed plan")
            starting = _object(payload["starting_outputs"])
            file_outputs = {name for name in stage.outputs if run.artifact_mapping[name]["kind"] == "files"}
            if starting.keys() != file_outputs or not all(
                    _valid_file_records(files, allow_missing=True) for files in starting.values()):
                raise ValueError("invalid starting output evidence")
            for name in file_outputs:
                if starting[name] != dict.fromkeys(destinations[name]):
                    raise ValueError(f"starting output paths differ from the fixed binding for {name!r}")
            reused = _object(payload["reused_originals"])
            expected_reused = {name for name in stage.outputs if run.artifact_mapping[name].get("reuse_original")}
            if reused.keys() != expected_reused or any(
                not _valid_file_records(files) or files.keys() != set(run.artifact_mapping[name]["paths"])
                for name, files in reused.items()
            ):
                raise ValueError("invalid reused original bindings")
            approval_uses.update(prior.id for prior in run.prerequisites(stage) if prior.kind == "approval")
            used_attempts.add(attempt_id)
            stages[stage_id] = StageRecord(StageStatus.IN_PROGRESS, attempt_id, {
                **{key: value for key, value in payload.items() if key != "claim"},
            }, started_order=sequence)
            open_attempt = (stage_id, attempt_id)
            claim = None
            continue

        if kind in (RecordKind.APPROVAL, RecordKind.APPROVAL_PENDING):
            _shape(payload, "evidence", "links")
            if (open_attempt or attempt_id is not None or stage.kind != "approval" or stage_id in approval_uses
                    or record.status not in (StageStatus.PENDING, StageStatus.SUCCEEDED)
                    or (record.status is StageStatus.PENDING and run.next_stage() != stage)):
                raise ValueError(f"illegal or already used approval {stage_id!r}")
            _check_prerequisites(run, stage)
            evidence = _object(payload["evidence"])
            _validate_inputs(run, stage, {**evidence, "links": payload["links"]})
            _validate_originals(run, stage, {**evidence, "links": payload["links"]})
            if evidence["artifacts"]:
                directory = receipt_directory(run.id, evidence["receipt_id"])
                if any(set(item["files"]) != {
                    (directory / raw).as_posix() for raw in mapping[name]["paths"]
                } for name, item in evidence["artifacts"].items()):
                    raise ValueError("approval outputs differ from their receipt reservation")
            pending = record.evidence.get("pending_approval")
            if kind is RecordKind.APPROVAL_PENDING:
                receipt_id = evidence.get("receipt_id")
                if pending or receipt_id in receipt_ids:
                    raise ValueError("conflicting pending approval")
                receipt_directory(run.id, receipt_id)
                receipt_ids.add(receipt_id)
                updated = replace(record, evidence={**record.evidence, "pending_approval": evidence})
            else:
                _shape(evidence, "approval", "inputs", "artifacts", "receipt_id", "originals")
                approved = evidence["approval"]["decision"] == "approve"
                if approved and (pending is None or any(evidence[key] != pending[key] for key in evidence)):
                    raise ValueError("approval does not match its pending decision")
                if not approved and pending is not None:
                    raise ValueError("cannot reject a pending approval")
                history = list(record.evidence.get("approval_history", []))
                if "approval" in record.evidence:
                    history.append({key: record.evidence[key] for key in (
                        "approval", "inputs", "artifacts", "approval_invalidation", "receipt_id", "originals",
                    ) if key in record.evidence})
                if history:
                    evidence["approval_history"] = history
                status = StageStatus.SUCCEEDED if approved else StageStatus.REJECTED
                updated = StageRecord(status, None, evidence, started_order=sequence)
                if approved:
                    run.producer_records[stage_id] = sequence
                else:
                    terminal = True
            approval_uses.update(prior.id for prior in run.prerequisites(stage) if prior.kind == "approval")
            _validate_approval_record(run_id, stage, updated)
            stages[stage_id] = updated
            continue

        if open_attempt != (stage_id, attempt_id):
            raise ValueError(f"orphan, foreign or closed attempt record for {stage_id!r}")
        evidence = dict(record.evidence)
        if kind is RecordKind.HOLD:
            _shape(payload, "reason")
            if not _nonblank(payload["reason"]) or attempt_id in holds or stage.kind != "agent":
                raise ValueError("invalid project effect hold")
            holds.add(attempt_id)
        elif kind is RecordKind.DISPATCH:
            _shape(payload, "operation", "worker", "acquisition", "workspace")
            if (stage.kind != "agent" or "dispatch" in evidence or attempt_id in holds
                    or payload["operation"] != attempt_id or not isinstance(payload["worker"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", payload["worker"])
                    or payload["acquisition"] != agent_acquisition(stage)):
                raise ValueError("invalid worker dispatch")
            workspace = payload["workspace"]
            if payload["acquisition"] == "workspace":
                _shape(workspace, "inputs", "unit", "intent")
                for key, pattern in (("inputs", r"[0-9a-f]{64}"), ("intent", r"[0-9a-f]{64}"),
                                     ("unit", r"harness-worker-[0-9a-f]{32}\.service")):
                    if not isinstance(workspace[key], str) or not re.fullmatch(pattern, workspace[key]):
                        raise ValueError("invalid workspace dispatch identity")
            elif workspace is not None:
                raise ValueError("controlled review dispatch cannot reserve a workspace capture")
            stages[stage_id] = replace(record, evidence={**evidence, "dispatch": payload})
        elif kind in (RecordKind.GATE_PASS, RecordKind.GATE_NEGATIVE, RecordKind.PUBLICATION):
            key = kind.value
            if evidence.keys() & {"gate_pass", "gate_negative", "artifact_publication"} or attempt_id in holds:
                raise ValueError("duplicate or incompatible execution checkpoint")
            if kind is RecordKind.GATE_NEGATIVE:
                _shape(payload, "version", "inputs", "links")
                if (stage.id != "quality-gate" or stage.kind != "deterministic_gate"
                        or type(payload["version"]) is not int or payload["version"] != GATE_PASS_VERSION
                        or payload["inputs"] != evidence["inputs"]):
                    raise ValueError("invalid negative gate checkpoint")
                _validate_inputs(run, stage, payload)
            else:
                outputs = _gate_pass(payload, stage, attempt_id)
                _validate_output_bindings(run, outputs, evidence["starting_outputs"], source="checkpoint")
                for name, files in evidence["reused_originals"].items():
                    if files != {logical_output_path(path): digest for path, digest in outputs[name]["files"].items()}:
                        raise ValueError("checkpoint differs from its reused original")
                execution = payload["execution"]
                if kind is RecordKind.GATE_PASS:
                    if stage.kind != "deterministic_gate" or execution is not None:
                        raise ValueError("unexpected gate pass")
                elif (stage.kind != "agent" or "dispatch" not in evidence
                      or validate_execution_evidence(execution) is not ExecutionStatus.SUCCESS):
                    raise ValueError("agent publication lacks attributable completion")
                if payload != publication_manifest(run, stage, attempt_id, evidence, outputs, execution,
                                                   handoff=payload.get("handoff")):
                    raise ValueError("checkpoint differs from the recorded attempt")
            stages[stage_id] = replace(record, evidence={**evidence, key: payload})
        elif kind is RecordKind.OUTCOME:
            _shape(payload, "status", "evidence", "resolution", "failure_kind")
            status = StageStatus(payload["status"])
            result = _object(payload["evidence"])
            if status not in (StageStatus.SUCCEEDED, StageStatus.FAILED, StageStatus.TIMED_OUT, StageStatus.STOPPED):
                raise ValueError("invalid attempt outcome")
            if result.keys() - {"artifacts", "diagnostics", "execution", "completion_error"}:
                raise ValueError("invalid attempt outcome evidence")
            _validate_outcome(stage, status, result)
            resolution = payload["resolution"]
            if resolution is not None:
                _shape(resolution, "operator", "recorded_at", "prior_work_stopped")
                if (not _nonblank(resolution["operator"]) or resolution["prior_work_stopped"] is not True
                        or not _recorded_at(resolution["recorded_at"])):
                    raise ValueError("invalid interruption resolution")
                if status not in (StageStatus.SUCCEEDED, StageStatus.STOPPED):
                    raise ValueError("interruption resolution conflicts with the attempt outcome")
            failure_kind = payload["failure_kind"]
            if status is StageStatus.SUCCEEDED:
                if failure_kind is not None or attempt_id in holds or "gate_negative" in evidence:
                    raise ValueError("successful attempt conflicts with its failure or hold")
                _check_prerequisites(run, stage)
                outputs = _validate_artifact_records(result["artifacts"], stage.outputs)
                _validate_output_bindings(run, outputs, evidence["starting_outputs"], source="outcome")
                if stage.kind == "deterministic_gate" and _gate_pass(evidence.get("gate_pass"), stage, attempt_id) != outputs:
                    raise ValueError("saved gate pass differs from output evidence")
                if stage.kind == "agent":
                    publication = evidence.get("artifact_publication")
                    if publication is None:
                        raise ValueError("Agent recovery and completion require a sealed publication")
                    if publication["artifacts"] != outputs or publication["execution"] != result.get("execution"):
                        raise ValueError("saved agent publication differs from outcome evidence")
                run.producer_records[stage_id] = sequence
            else:
                if failure_kind not in ("terminal", "technical", "product"):
                    raise ValueError("missing typed failure outcome")
                if ((failure_kind == "product") != ("gate_negative" in evidence)
                        or (failure_kind == "product" and status is not StageStatus.FAILED)):
                    raise ValueError("incompatible product failure outcome")
                if stage.kind == "agent" and attempt_id not in holds:
                    raise ValueError("unverified external effects require a project hold")
                if status is StageStatus.STOPPED and (resolution is None or result or failure_kind != "terminal"):
                    raise ValueError("invalid stopped attempt")
                if status is not StageStatus.STOPPED and evidence.keys() & {"gate_pass", "artifact_publication"}:
                    raise ValueError("attempt outcome conflicts with its positive checkpoint")
                terminal = True
                run = replace(run, stopped=status is StageStatus.STOPPED)
            stages[stage_id] = replace(record, status=status, evidence={**evidence, **result}, resolution=resolution)
            open_attempt = None
        else:
            raise ValueError("unexpected history record")
    if open_attempt:
        holds.add(open_attempt[1])
    return replace(run, holds=tuple(sorted(holds)), approval_uses=tuple(sorted(approval_uses)))

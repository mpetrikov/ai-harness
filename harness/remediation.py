"""Read-only eligibility and original inputs for a proposed product correction."""

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from .approval_evidence import approved_writer_ownership
from .artifacts import ArtifactBinding, ArtifactError, GitRevisions
from .attempt_artifacts import canonical_path, input_path, logical_output_path, verify_file
from .checks import integration_diff
from .effect_evidence import FailureKind, digest
from .lifecycle import _check_prerequisites, _input_links
from .run_state import PlannedStage, RunSnapshot, StageRecord, StageStatus, _verify_gates, _verify_negative_gate
from .stage_evidence import artifact_binding, verify_original_index
from .trusted_import import _owned, source_binding
from .workflow import SDLC_CONTRACT


@dataclass(frozen=True)
class OriginalFile:
    logical_path: str
    retained_path: str
    digest: str


@dataclass(frozen=True)
class OriginalBinding:
    stage_id: str
    attempt_id: str | None
    producer: int | None
    purpose: str
    files: tuple[OriginalFile, ...] = ()
    revision: str | None = None


@dataclass(frozen=True)
class FeedbackContext:
    project_root: Path
    revision: str
    plan: tuple[PlannedStage, ...]
    originals: Mapping[str, OriginalBinding]
    defects: tuple[str, ...]
    ignored_mappings: tuple[tuple[str, str], ...]

    def read_original(self, artifact: str, relative_path: str) -> bytes:
        """Resolve a reference within one artifact identity and recheck the bytes."""
        binding = self.originals.get(artifact)
        if binding is not None:
            for file in binding.files:
                if relative_path in (file.logical_path, file.retained_path):
                    return verify_file(self.project_root, file.retained_path, file.digest)
        raise ArtifactError(f"Stale or unknown original reference for {artifact!r} at {relative_path!r}")


@dataclass(frozen=True)
class RemediationRequestContext:
    target: PlannedStage
    prior_attempt: StageRecord
    approval_stages: tuple[str, ...]
    source_paths: tuple[str, ...]
    test_paths: tuple[str, ...]
    operations: tuple[str, ...]
    output_bindings: Mapping[str, ArtifactBinding]
    operator_changes: Mapping[str, Mapping[str, str]]
    instructions: str
    feedback: FeedbackContext


@dataclass(frozen=True)
class RemediationEligibility:
    run_id: str
    iteration: int
    gate_attempt: str | None
    remaining: int
    holds: tuple[str, ...]
    reason: str
    feedback: FeedbackContext | None = None
    request: RemediationRequestContext | None = None
    token: str | None = None
    detail: str = ""


def _feedback(run: RunSnapshot, gate: PlannedStage, record: StageRecord) -> FeedbackContext:
    _check_prerequisites(run, gate)
    _verify_gates(None, run, gate)
    defects = _verify_negative_gate(run, gate, record.evidence)
    if record.evidence["gate_negative"]["links"] != _input_links(run, gate):
        raise ArtifactError("Quality Gate no longer binds the active producers")

    originals = {}
    ignored = []
    for stage in (*run.prerequisites(gate), gate):
        saved = run.stages[stage.id]
        verify_original_index(run, saved.evidence["originals"])
        for name, item in saved.evidence["originals"].items():
            if prior := originals.get(name):
                if prior.purpose == "input" and (
                    prior.revision != item["revision"]
                    or {f.retained_path: f.digest for f in prior.files} != (item["files"] or {})
                ):
                    raise ArtifactError(f"Conflicting saved inputs for {name!r}")
                continue
            files = []
            for path, expected in (saved.evidence["inputs"][name]["files"] or {}).items():
                retained = input_path(run.id, path, expected).as_posix()
                verify_file(run.project_root, path, expected)
                files.append(OriginalFile(path, retained, expected))
            originals[name] = OriginalBinding(stage.id, saved.attempt_id, None, "input",
                                              tuple(files), item["revision"])
        for name, item in saved.evidence.get("artifacts", {}).items():
            files = tuple(OriginalFile(logical_output_path(path), path, expected)
                          for path, expected in (item["files"] or {}).items())
            originals[name] = OriginalBinding(stage.id, saved.attempt_id, run.producer_records[stage.id],
                                              "output", files, item["revision"])
            ignored.extend((name, file.logical_path) for file in files
                           if os.path.lexists(run.project_root / file.logical_path)
                           and not source_binding(run, stage, name, file.logical_path))

    revision = originals["integrated-revision"].revision
    baseline = originals["source-baseline"].revision
    if revision is None or baseline is None or record.evidence["checkout"] != revision:
        raise ArtifactError("Quality Gate requires the failed checkout and original source baseline")
    feedback = FeedbackContext(run.project_root, revision, run.plan, MappingProxyType(originals), defects,
                               tuple(sorted(ignored)))
    diff = originals["code-review-diff"].files
    if (len(diff) != 1 or feedback.read_original("code-review-diff", diff[0].logical_path)
            != integration_diff(GitRevisions(run.project_root), baseline, revision)):
        raise ArtifactError("Integration diff differs from the original baseline and failed revision")
    return feedback


def _targets(run: RunSnapshot, report: str, changes: Mapping[str, str]) -> set[str]:
    paths = tuple((canonical_path(path).as_posix(), operation) for path, operation in changes.items())
    return {
        writer for writer in run.policy["routes"]
        if (report != "design-review-result" or writer == "frontend-implementation")
        and paths and all(_owned(path, run.ownership[writer]) and operation in run.ownership[writer]["operations"]
                          for path, operation in paths)
    }


def _operation_refusal(revision: str, git: GitRevisions, changes: Mapping[str, Mapping[str, str]]) -> str | None:
    proposed: dict[str, str] = {}
    for items in changes.values():
        for path, operation in items.items():
            if proposed.setdefault(path, operation) != operation:
                return "conflicting_proposed_operations"

    modes = {}
    for entry in git._git_bytes("ls-tree", "-r", "-t", "-z", revision).split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            modes[os.fsdecode(path)] = metadata.split(b" ", 1)[0]
    for path, operation in proposed.items():
        if operation == "add":
            if path in modes or any(
                modes.get(parent.as_posix(), b"040000") != b"040000"
                or proposed.get(parent.as_posix()) == "add"
                for parent in PurePosixPath(path).parents
            ):
                return "inapplicable_proposed_operation"
        elif modes.get(path) not in {b"100644", b"100755"}:
            return "inapplicable_proposed_operation"
    return None


def inspect_remediation(
    run: RunSnapshot, holds: Mapping[str, str], changes: Mapping[str, Mapping[str, str]] | None, instructions: str,
) -> RemediationEligibility:
    stage = run.next_stage()
    gate = run.stages.get("quality-gate")
    result = RemediationEligibility(run.id, run.iteration, gate.attempt_id if gate else None,
                                    run.policy["remediation_iterations"] - run.iteration,
                                    tuple(sorted(holds)), "no_current_product_failure")
    if (run.workflow_contract != SDLC_CONTRACT or stage is None or stage.id != "quality-gate"
            or gate is None or gate.status is not StageStatus.FAILED or gate.failure_kind is not FailureKind.PRODUCT
            or "gate_negative" not in gate.evidence):
        return result
    try:
        approved_ownership = approved_writer_ownership(run)
        if approved_ownership is None:
            raise ArtifactError("Missing architecture approval for the failed revision")
        # Check historical production and receipts against the approved scope.
        # Only an unchanged plan can contribute authority to a new request.
        feedback = _feedback(replace(run, ownership=approved_ownership), stage, gate)
    except (ValueError, KeyError) as exc:
        return replace(result, reason="stale_remediation_bindings", detail=str(exc))
    result = replace(result, feedback=feedback)
    if run.ownership != approved_ownership:
        return replace(result, reason="changed_approved_ownership")
    if holds:
        return replace(result, reason="project_effect_hold")
    if run.stopped or run.complete:
        return replace(result, reason="closed_run")
    if not result.remaining:
        return replace(result, reason="remediation_allowance_exhausted")
    if not run.policy["routes"]:
        return replace(result, reason="no_applicable_writer")
    if changes is None:
        return replace(result, reason="operator_assessment_required")
    if (not isinstance(changes, Mapping) or changes.keys() != set(feedback.defects)
            or not isinstance(instructions, str)
            or any(not isinstance(items, Mapping)
                   or any(not isinstance(path, str) or operation not in ("add", "edit", "delete")
                          for path, operation in items.items()) for items in changes.values())):
        return replace(result, reason="invalid_operator_assessment")
    changes = {name: dict(items) for name, items in changes.items()}
    try:
        targets = [_targets(run, name, items) for name, items in changes.items()]
    except ArtifactError as exc:
        return replace(result, reason="invalid_operator_assessment", detail=str(exc))
    if not all(targets):
        return replace(result, reason="outside_approved_ownership")
    eligible = set.intersection(*targets)
    if len(eligible) != 1:
        return replace(result, reason="incompatible_targets")
    try:
        refusal = _operation_refusal(feedback.revision, GitRevisions(run.project_root), changes)
    except ArtifactError as exc:
        return replace(result, reason="stale_remediation_bindings", detail=str(exc))
    if refusal:
        return replace(result, reason=refusal)
    [target] = (item for item in run.plan if item.id in eligible)
    ownership = run.ownership[target.id]
    request = RemediationRequestContext(
        target, run.stages[target.id], tuple(ownership["approvals"]), tuple(ownership["source"]),
        tuple(ownership["tests"]), tuple(ownership["operations"]),
        MappingProxyType({name: artifact_binding(run, name) for name in target.outputs}),
        MappingProxyType({name: MappingProxyType(items) for name, items in changes.items()}),
        instructions, feedback,
    )
    token = digest({
        "action": "remediation", "run": run.id, "iteration": run.iteration, "version": run.history_version,
        "gate": gate.attempt_id, "revision": feedback.revision, "target": asdict(target), "ownership": ownership,
        "originals": {name: asdict(binding) for name, binding in feedback.originals.items()},
        "outputs": {name: asdict(binding) for name, binding in request.output_bindings.items()},
        "changes": changes, "instructions": instructions,
    })
    return replace(result, reason="eligible", request=request, token=token)

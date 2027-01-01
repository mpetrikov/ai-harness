"""Review snapshots and receipt evidence for human decisions."""

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from .artifacts import (
    ArtifactError, ArtifactEvidence, GitRevisions, require_artifact_destination, require_untracked_artifact_storage,
)
from .attempt_artifacts import inspect_path, receipt_directory, validate_templates
from .run_state import PlannedStage, RunSnapshot, StageStatus
from .stage_evidence import artifact_binding, resolve_inputs


@dataclass(frozen=True)
class ApprovalReview:
    run_id: str
    stage_id: str
    review_id: str
    inputs: dict[str, ArtifactEvidence]
    ownership: dict | None = None
    stale_reason: str | None = None
    pending_decision: dict[str, object] | None = None


def approved_writer_ownership(run: RunSnapshot) -> dict | None:
    record = run.stages.get("architecture-approval")
    if record is not None and record.status is StageStatus.SUCCEEDED:
        return record.evidence["approval"]["ownership"]
    return None


def review_id(run_id: str, stage_id: str, inputs: Mapping[str, object], ownership: dict | None = None) -> str:
    content = {"run_id": run_id, "stage_id": stage_id, "inputs": inputs}
    if ownership is not None:
        content["ownership"] = ownership
    return sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def build_review(run: RunSnapshot, stage: PlannedStage) -> ApprovalReview:
    if stage.id == "release-approval":
        required = {"verified-release-candidate", "release-notes", "integrated-revision", "quality-gate-evidence"}
        if not required.issubset(stage.required_artifacts):
            raise ArtifactError("Saved release approval lacks revision or quality evidence. Create a new run")
    inputs = resolve_inputs(run, stage, GitRevisions(run.project_root), check_checkout=False)
    if stage.id == "release-approval":
        quality = run.stages.get("quality-gate")
        if (
            quality is None or not any(item.id == "quality-gate" and item.kind == "deterministic_gate"
                                       for item in run.prerequisites(stage))
            or inputs["integrated-revision"].revision is None
            or quality.evidence.get("inputs", {}).get("integrated-revision") != asdict(inputs["integrated-revision"])
            or quality.evidence.get("artifacts", {}).get("quality-gate-evidence") != asdict(inputs["quality-gate-evidence"])
        ):
            raise ArtifactError("Release approval requires quality evidence for the integrated revision")
    ownership = run.ownership if stage.id == "architecture-approval" else None
    identity = review_id(run.id, stage.id, {name: asdict(item) for name, item in inputs.items()}, ownership)
    return ApprovalReview(run.id, stage.id, identity, inputs, ownership=ownership)


def receipt_content(
    run_id: str, stage_id: str, identity: str, inputs: Mapping[str, object], operator: str,
    ownership: dict | None = None,
) -> str:
    content = {
        "run_id": run_id, "stage_id": stage_id, "review_id": identity, "inputs": inputs,
        "decision": "approve", "operator": operator,
    }
    if ownership is not None:
        content["ownership"] = ownership
    return json.dumps(content, indent=2, sort_keys=True) + "\n"


def receipt_outputs(
    run: RunSnapshot, stage: PlannedStage, receipt_id: str, content: str, *, fresh: bool,
) -> tuple[dict[str, tuple[Path, ...]], dict[str, dict]]:
    validate_templates(run.artifact_mapping, set(stage.outputs))
    require_untracked_artifact_storage(run.project_root)
    directory = receipt_directory(run.id, receipt_id)
    if fresh and os.path.lexists(run.project_root / directory):
        raise ArtifactError(f"Receipt directory is already occupied: {receipt_id}")
    paths = {}
    for name in stage.outputs:
        binding = artifact_binding(run, name)
        if binding.kind != "files" or binding.reuse_original:
            raise ArtifactError(f"Approval receipt {name!r} needs generated files")
        if fresh:
            for raw in binding.paths:
                inspect_path(run.project_root, raw, fresh=True)
                require_artifact_destination(run.project_root, Path(raw))
        paths[name] = tuple(run.project_root / directory / raw for raw in binding.paths)
        for path in paths[name]:
            inspect_path(run.project_root, path.relative_to(run.project_root).as_posix(), internal=True, fresh=fresh)
    digest = sha256(content.encode()).hexdigest()
    evidence = {
        name: asdict(ArtifactEvidence("files", files={path.relative_to(run.project_root).as_posix(): digest
                                                      for path in files}))
        for name, files in paths.items()
    }
    return paths, evidence

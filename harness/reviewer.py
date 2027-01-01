"""Validate and publish the supervised reviewer response independently of its backend."""

import json
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .artifacts import ArtifactError, ArtifactEvidence, publish_new_file
from .stage_evidence import report_template, strict_report_json, validate_report_pair

if TYPE_CHECKING:
    from .run_state import PlannedStage, RunSnapshot


def response_template(
    stage_id: str, attempt_id: str, revision: str, *, run_id: str, iteration: int,
) -> dict[str, str | dict]:
    result = f"{stage_id}-result"
    return {
        f"{stage_id}-findings": "Nonempty Markdown findings, including blockers or scope limits",
        result: report_template(result, stage_id, attempt_id, revision, run_id=run_id, iteration=iteration),
    }


class MalformedReviewResponse(ArtifactError):
    """Invalid reviewer output detected before the first publication write."""


def review_response_bytes(
    text: str, stage_id: str, attempt_id: str, revision: str, *, run_id: str, iteration: int,
) -> dict[str, bytes]:
    findings_id, result_id = f"{stage_id}-findings", f"{stage_id}-result"
    try:
        response = strict_report_json(text)
        if not isinstance(response, dict) or response.keys() != {findings_id, result_id}:
            raise ArtifactError("Reviewer response must contain exactly the stage's findings and result artifacts")
        findings, report = response[findings_id], response[result_id]
        if not isinstance(findings, str):
            raise ArtifactError("Reviewer findings must be nonempty Markdown text")
        content = findings.encode("utf-8")
        validate_report_pair(
            report, content, result_id, stage_id, attempt_id, revision, run_id=run_id, iteration=iteration,
        )
        return {findings_id: content, result_id: (json.dumps(report) + "\n").encode("utf-8")}
    except (ArtifactError, UnicodeError) as exc:
        raise MalformedReviewResponse(str(exc)) from exc


def publish_review_response(
    run: "RunSnapshot", stage: "PlannedStage", attempt_id: str, text: str,
    inputs: Mapping[str, ArtifactEvidence], paths: Mapping[str, tuple[Path, ...]],
) -> dict[str, ArtifactEvidence]:
    revision = inputs["integrated-revision"].revision
    assert revision is not None
    contents = review_response_bytes(text, stage.id, attempt_id, revision, run_id=run.id, iteration=run.iteration)
    published = {}
    for name, content in contents.items():
        [path] = paths[name]
        relative = path.relative_to(run.project_root)
        publish_new_file(run.project_root, relative, content)
        published[name] = ArtifactEvidence("files", files={relative.as_posix(): sha256(content).hexdigest()})
    return published


def verify_review_publication(stage: "PlannedStage", attempt_id: str, started: Mapping, seal: Mapping) -> None:
    revision = started["inputs"]["integrated-revision"]["revision"]
    contents = review_response_bytes(
        seal["execution"]["text"], stage.id, attempt_id, revision, run_id=seal["run_id"], iteration=seal["iteration"],
    )
    for name, content in contents.items():
        [path] = started["destinations"][name]
        if seal["artifacts"][name]["files"] != {path: sha256(content).hexdigest()}:
            raise ArtifactError(f"Published artifact {name!r} differs from the verified reviewer response")

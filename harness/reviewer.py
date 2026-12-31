"""Validate and publish the supervised reviewer response independently of its backend."""

import json
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .artifacts import ArtifactError, ArtifactEvidence, publish_new_file
from .stage_evidence import report_template

if TYPE_CHECKING:
    from .run_state import PlannedStage, RunSnapshot


def response_template(stage_id: str, attempt_id: str, revision: str) -> dict[str, str | dict]:
    result = f"{stage_id}-result"
    return {
        f"{stage_id}-findings": "Nonempty Markdown findings, including blockers or scope limits",
        result: report_template(result, stage_id, attempt_id, revision),
    }


class MalformedReviewResponse(ArtifactError):
    """Invalid reviewer output detected before the first publication write."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise MalformedReviewResponse("Reviewer response contains a duplicate JSON key")
        result[key] = value
    return result


def review_response_bytes(text: str, stage_id: str, attempt_id: str, revision: str) -> dict[str, bytes]:
    try:
        response = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise MalformedReviewResponse("Reviewer response must be one JSON object with unique keys") from exc
    findings_id, result_id = f"{stage_id}-findings", f"{stage_id}-result"
    if not isinstance(response, dict) or response.keys() != {findings_id, result_id}:
        raise MalformedReviewResponse("Reviewer response must contain exactly the stage's findings and result artifacts")
    findings, report = response[findings_id], response[result_id]
    if not isinstance(findings, str) or not findings.strip() or "\0" in findings:
        raise MalformedReviewResponse("Reviewer findings must be nonempty Markdown text")
    expected = report_template(result_id, stage_id, attempt_id, revision)
    if not isinstance(report, dict) or report.keys() != expected.keys() or type(report["passed"]) is not bool:
        raise MalformedReviewResponse("Reviewer result must match the report schema and include a boolean passed")
    if any(report[field] != value for field, value in expected.items() if field != "passed"):
        raise MalformedReviewResponse("Reviewer result has a mismatched artifact, stage, attempt or revision")
    try:
        return {findings_id: findings.encode("utf-8"), result_id: (json.dumps(report) + "\n").encode("utf-8")}
    except UnicodeError as exc:
        raise MalformedReviewResponse("Reviewer findings must be valid UTF-8 text") from exc


def publish_review_response(
    run: "RunSnapshot", stage: "PlannedStage", attempt_id: str, text: str,
    inputs: Mapping[str, ArtifactEvidence], paths: Mapping[str, tuple[Path, ...]],
) -> dict[str, ArtifactEvidence]:
    revision = inputs["integrated-revision"].revision
    assert revision is not None
    contents = review_response_bytes(text, stage.id, attempt_id, revision)
    published = {}
    for name, content in contents.items():
        [path] = paths[name]
        relative = path.relative_to(run.project_root)
        publish_new_file(run.project_root, relative, content)
        published[name] = ArtifactEvidence("files", files={relative.as_posix(): sha256(content).hexdigest()})
    return published


def verify_review_publication(stage: "PlannedStage", attempt_id: str, started: Mapping, seal: Mapping) -> None:
    revision = started["inputs"]["integrated-revision"]["revision"]
    contents = review_response_bytes(seal["execution"]["text"], stage.id, attempt_id, revision)
    for name, content in contents.items():
        [path] = started["destinations"][name]
        if seal["artifacts"][name]["files"] != {path: sha256(content).hexdigest()}:
            raise ArtifactError(f"Published artifact {name!r} differs from the verified reviewer response")

"""Artifact evidence checks shared by stage execution and recovery."""

import json
import re
from collections.abc import Mapping
from dataclasses import asdict
from enum import StrEnum
from hashlib import sha256
from pathlib import Path

from .artifacts import (
    ArtifactBinding, ArtifactError, ArtifactEvidence, GitRevisions, publish_new_file,
    require_artifact_destination, require_untracked_artifact_storage,
)
from .attempt_artifacts import (
    attempt_directory, inspect_path, output_paths, read_file, retain_input, validate_templates, verify_file,
)
from .run_state import PlannedStage, RunSnapshot, StageStatus, _gate_pass
from .workflow import REVIEW_RESPONSE


REPORT_FINDINGS = {
    "test-results": "defect-reports",
    "code-review-result": "code-review-findings",
    "design-review-result": "design-review-findings",
    "security-review-result": "security-review-findings",
}
REPORTS = frozenset(REPORT_FINDINGS)
REPORT_VERSION = 1


class ReportDisposition(StrEnum):
    PASS = "pass"
    DEFECT = "actionable-defect"
    BLOCKED = "blocked"
    UNRUN = "unrun"


REPORT_DECISION_INSTRUCTIONS = (
    'Use disposition "pass" with passed true. Use "actionable-defect", "blocked", or "unrun" '
    'with passed false. Explain defects and blockers in the paired findings artifact. '
)



class CheckoutDriftError(ArtifactError):
    """The current checkout cannot represent the recorded revision."""


def artifact_binding(run: RunSnapshot, artifact: str) -> ArtifactBinding:
    return ArtifactBinding.parse(artifact, run.artifact_mapping.get(artifact))


def _producer(run: RunSnapshot, artifact: str) -> PlannedStage | None:
    return next((stage for stage in run.plan if artifact in stage.outputs), None)


def _input_evidence(run: RunSnapshot, artifact: str) -> dict | None:
    producer = _producer(run, artifact)
    if producer is not None:
        record = run.stages[producer.id]
        artifacts = record.evidence.get("artifacts")
        if record.status is StageStatus.SUCCEEDED and isinstance(artifacts, dict):
            item = artifacts.get(artifact)
            if isinstance(item, dict):
                if producer.kind == "approval":
                    require_untracked_artifact_storage(run.project_root)
                else:
                    verify_saved_production(run, producer)
                return item
        raise ArtifactError(f"Artifact {artifact!r} lacks output evidence from stage {producer.id!r}")
    for stage in run.plan:
        if stage.kind == "approval":
            continue
        record = run.stages[stage.id]
        inputs = record.evidence.get("inputs")
        if record.status is StageStatus.SUCCEEDED and isinstance(inputs, dict) and artifact in inputs:
            item = inputs[artifact]
            if not isinstance(item, dict):
                raise ArtifactError(f"Artifact {artifact!r} has invalid saved input evidence")
            return item
    return None


def resolve_inputs(
    run: RunSnapshot, stage: PlannedStage, git: GitRevisions, *, check_checkout: bool = True,
) -> dict[str, ArtifactEvidence]:
    inputs = {}
    for name in stage.required_artifacts:
        binding = artifact_binding(run, name)
        saved = _input_evidence(run, name)
        if name == "source-baseline" and run.baseline is not None:
            saved = asdict(ArtifactEvidence("revision", revision=run.baseline))
        if binding.kind == "files":
            files = saved["files"] if _producer(run, name) is not None else None
            if files is None:
                try:
                    files = {path: sha256(read_file(run.project_root, path)).hexdigest() for path in binding.paths}
                except ArtifactError as exc:
                    raise ArtifactError(f"Artifact {name!r}: {exc}") from exc
            else:
                for path, digest in files.items():
                    verify_file(run.project_root, path, digest)
            current = ArtifactEvidence("files", files=files)
        else:
            revision = git.head() if saved is None else saved.get("revision")
            if not isinstance(revision, str):
                raise ArtifactError(f"Artifact {name!r} lacks a recorded Git commit ID")
            current = ArtifactEvidence("revision", revision=git.verify(revision))
            if _producer(run, name) is not None:
                git.verify_retained(run.id, revision)
        if saved is not None and saved != asdict(current):
            raise ArtifactError(f"Artifact {name!r} differs from its saved evidence")
        inputs[name] = current
    if check_checkout:
        verify_input_checkout(run, inputs, git)
    if integrated := inputs.get("integrated-revision"):
        for name in sorted(REPORTS.intersection(inputs)):
            producer = _producer(run, name)
            if (producer is None or run.stages[producer.id].evidence["inputs"].get("integrated-revision")
                    != asdict(integrated)):
                raise ArtifactError(f"Report {name!r} was not produced against the integrated revision")
    return inputs


def verify_input_checkout(run: RunSnapshot, inputs: Mapping[str, ArtifactEvidence], git: GitRevisions) -> None:
    for name, item in inputs.items():
        if item.revision is not None and _producer(run, name) is not None:
            verify_checkout(git, name, item.revision)


def verify_checkout(git: GitRevisions, name: str, revision: str, *, clean: bool = True) -> None:
    try:
        head = git.head(clean=clean)
    except ArtifactError as exc:
        raise CheckoutDriftError(str(exc)) from exc
    if head != revision:
        raise CheckoutDriftError(f"Artifact {name!r} does not match the checked-out revision")


def capture_outputs(
    run: RunSnapshot, stage: PlannedStage, revisions: Mapping[str, str], paths: Mapping[str, list[str]],
) -> dict[str, dict]:
    outputs = {}
    for name in stage.outputs:
        binding = artifact_binding(run, name)
        if binding.kind == "files":
            item = ArtifactEvidence("files", files={
                path: sha256(read_file(run.project_root, path, internal=True)).hexdigest() for path in paths[name]
            })
        else:
            revision = revisions.get(name)
            if not isinstance(revision, str):
                raise ArtifactError(f"Artifact {name!r} lacks revision evidence from a trusted check")
            GitRevisions(run.project_root).verify_retained(run.id, revision)
            item = ArtifactEvidence("revision", revision=revision)
        outputs[name] = asdict(item)
    return outputs


def report_template(
    artifact: str, stage_id: str, attempt_id: str, revision: str, *, run_id: str, iteration: int,
) -> dict[str, str | int | bool]:
    return {
        "version": REPORT_VERSION,
        "run_id": run_id,
        "iteration": iteration,
        "artifact_id": artifact,
        "stage_id": stage_id,
        "attempt_id": attempt_id,
        "revision": revision,
        "findings_artifact_id": REPORT_FINDINGS[artifact],
        "passed": False,
        "disposition": ReportDisposition.UNRUN,
    }


def strict_report_json(content: str | bytes) -> object:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ArtifactError("Report contains a duplicate JSON key")
            result[key] = value
        return result

    try:
        if isinstance(content, bytes):
            content = content.decode("utf-8")
        return json.loads(content, object_pairs_hook=unique_object)
    except ArtifactError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ArtifactError("Report must be valid UTF-8 JSON with unique keys") from exc


def validate_report_pair(
    report: object, findings: bytes, artifact: str, stage_id: str, attempt_id: str, revision: str,
    *, run_id: str, iteration: int,
) -> ReportDisposition:
    expected = report_template(artifact, stage_id, attempt_id, revision, run_id=run_id, iteration=iteration)
    if not isinstance(report, dict) or report.keys() != expected.keys():
        raise ArtifactError(f"Report {artifact!r} has unsupported or missing fields")
    for key in expected.keys() - {"passed", "disposition"}:
        if type(report[key]) is not type(expected[key]) or report[key] != expected[key]:
            raise ArtifactError(f"Report {artifact!r} has a mismatched {key}")
    if type(report["disposition"]) is not str:
        raise ArtifactError(f"Report {artifact!r} requires a string disposition")
    try:
        disposition = ReportDisposition(report["disposition"])
    except ValueError as exc:
        raise ArtifactError(f"Report {artifact!r} has an unsupported disposition") from exc
    if type(report["passed"]) is not bool or report["passed"] != (disposition is ReportDisposition.PASS):
        raise ArtifactError(f"Report {artifact!r} requires a boolean passed value consistent with disposition")
    try:
        text = findings.decode("utf-8")
    except UnicodeError as exc:
        raise ArtifactError(f"Report {artifact!r} findings must be valid UTF-8 text") from exc
    if not text.strip() or "\\0" in text:
        raise ArtifactError(f"Report {artifact!r} findings must be nonempty text")
    return disposition


def _read_report_pair(
    run: RunSnapshot, outputs: Mapping[str, dict], artifact: str, stage_id: str, attempt_id: str, revision: str,
) -> ReportDisposition:
    pair = {}
    paths = set()
    for name in (artifact, REPORT_FINDINGS[artifact]):
        files = outputs.get(name, {}).get("files")
        if not files or len(files) != 1:
            raise ArtifactError(f"Report {artifact!r} requires a distinct original binding for {name!r}")
        [(path, digest)] = files.items()
        paths.add(path)
        pair[name] = verify_file(run.project_root, path, digest)
    if len(paths) != 2:
        raise ArtifactError(f"Report {artifact!r} and its findings share a file")
    return validate_report_pair(
        strict_report_json(pair[artifact]), pair[REPORT_FINDINGS[artifact]], artifact, stage_id, attempt_id, revision,
        run_id=run.id, iteration=run.iteration,
    )


def quality_reports(run: RunSnapshot, inputs: Mapping[str, ArtifactEvidence]) -> dict[str, ReportDisposition]:
    integrated = inputs.get("integrated-revision")
    if integrated is None or integrated.revision is None:
        raise ArtifactError("Quality verification requires integrated revision evidence")
    applicable = {"test-results", "code-review-result"} | {
        artifact for stage in run.plan for artifact in REPORTS.intersection(stage.outputs)
    }
    reports = {}
    producer_links = set()
    for artifact in (name for name in REPORT_FINDINGS if name in applicable):
        producer = _producer(run, artifact)
        if producer is None:
            raise ArtifactError(f"Report {artifact!r} has no producer in the saved plan")
        record = run.stages[producer.id]
        link = run.producer_records.get(producer.id)
        if (record.status is not StageStatus.SUCCEEDED or record.attempt_id is None
                or link is None or link in producer_links):
            raise ArtifactError(f"Report {artifact!r} requires a distinct current producer")
        producer_links.add(link)
        if record.evidence["inputs"].get("integrated-revision") != asdict(integrated):
            raise ArtifactError(f"Report {artifact!r} was not produced against the integrated revision")
        outputs = record.evidence["artifacts"]
        for name in (artifact, REPORT_FINDINGS[artifact]):
            if name not in inputs or outputs.get(name) != asdict(inputs[name]):
                raise ArtifactError(f"Quality verification requires current original evidence for {name!r}")
        reports[artifact] = _read_report_pair(run, outputs, artifact, producer.id, record.attempt_id, integrated.revision)
    return reports


def quality_defects(run: RunSnapshot, inputs: Mapping[str, ArtifactEvidence]) -> tuple[str, ...]:
    reports = quality_reports(run, inputs)
    blocked = [name for name, verdict in reports.items()
               if verdict in (ReportDisposition.BLOCKED, ReportDisposition.UNRUN)]
    if blocked:
        raise ArtifactError(f"Quality verification blocked by reports: {', '.join(blocked)}")
    return tuple(name for name, verdict in reports.items() if verdict is ReportDisposition.DEFECT)


def prepare_outputs(
    run: RunSnapshot, stage: PlannedStage, inputs: Mapping[str, ArtifactEvidence], attempt_id: str,
) -> tuple[dict[str, tuple[Path, ...]], dict[str, list[str]]]:
    from .trusted_import import source_binding

    generated = set(stage.outputs)
    validate_templates(run.artifact_mapping, generated)
    if REPORTS.intersection(stage.outputs):
        for name in REPORTS.intersection(stage.outputs):
            findings = REPORT_FINDINGS[name]
            if findings not in stage.outputs:
                raise ArtifactError(f"Report {name!r} requires its own findings output")
            artifact_binding(run, name).require_generated_file(name)
            artifact_binding(run, findings).require_generated_file(findings)
        integrated = inputs.get("integrated-revision")
        if integrated is None or not integrated.revision:
            raise ArtifactError(f"Reports for {stage.id!r} require the integrated revision")
    root = run.project_root
    require_untracked_artifact_storage(root)
    directory = attempt_directory(run.id, attempt_id)
    if (root / directory).exists() or (root / directory).is_symlink():
        raise ArtifactError(f"Attempt directory is already occupied: {attempt_id}")
    destinations = output_paths(run.id, attempt_id, run.artifact_mapping, stage.outputs)
    paths = {}
    for name in stage.outputs:
        binding = artifact_binding(run, name)
        if binding.kind == "revision" and stage.kind != "deterministic_gate":
            raise ArtifactError(f"Artifact {name!r} requires revision evidence from a trusted check")
        if binding.reuse_original and (stage.kind != "agent" or stage.modifies_source):
            raise ArtifactError(f"Artifact {name!r} cannot reuse an original for stage {stage.id!r}")
        for raw in binding.paths:
            if source_binding(run, stage, name, raw):
                continue
            inspect_path(root, raw, fresh=not binding.reuse_original)
            if not binding.reuse_original:
                ignored = stage.output_contract == REVIEW_RESPONSE or name == "code-review-diff"
                require_artifact_destination(root, Path(raw), ignored=ignored)
        paths[name] = tuple(root / directory / "staging" / raw for raw in binding.paths)
        for raw in destinations[name]:
            inspect_path(root, raw, internal=True, fresh=True)
    return paths, destinations


def retain_inputs(run: RunSnapshot, inputs: Mapping[str, ArtifactEvidence]) -> dict[str, ArtifactEvidence]:
    originals = {}
    for name, item in inputs.items():
        if item.files is None:
            GitRevisions(run.project_root).retain(run.id, item.revision)
            originals[name] = item
        elif _producer(run, name) is not None:
            originals[name] = item
        else:
            originals[name] = ArtifactEvidence("files", files={
                retain_input(run.project_root, run.id, raw, digest): digest for raw, digest in item.files.items()
            })
    return originals


def verify_original_index(run: RunSnapshot, originals: Mapping[str, dict]) -> None:
    for item in originals.values():
        if item["kind"] == "revision":
            GitRevisions(run.project_root).verify_retained(run.id, item["revision"])
        else:
            for path, digest in item["files"].items():
                verify_file(run.project_root, path, digest)


def publish_outputs(
    run: RunSnapshot, stage: PlannedStage, attempt_id: str, starting: Mapping, revisions: Mapping[str, str],
    claims: Mapping[str, ArtifactEvidence],
) -> dict[str, dict]:
    root = run.project_root
    require_untracked_artifact_storage(root)
    git = GitRevisions(root)
    sources = {}
    revision_names = {name for name in stage.outputs if artifact_binding(run, name).kind == "revision"}
    if revisions.keys() != revision_names:
        raise ArtifactError("Trusted revision claims must match the declared revision outputs")
    generated = set(stage.outputs) - revision_names - starting["reused_originals"].keys()
    if claims.keys() != generated:
        raise ArtifactError("Trusted file claims must match the complete generated output group")
    staging = attempt_directory(run.id, attempt_id) / "staging"
    for name, claim in claims.items():
        expected = {(staging / path).as_posix() for path in artifact_binding(run, name).paths}
        if (not isinstance(claim, ArtifactEvidence) or claim.kind != "files" or claim.revision is not None
                or not isinstance(claim.files, Mapping) or claim.files.keys() != expected
                or any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                       for digest in claim.files.values())):
            raise ArtifactError(f"Trusted check or agent claims differ from staged output {name!r}")
    outputs = {name: asdict(ArtifactEvidence("revision", revision=revision))
               for name, revision in revisions.items()}
    for name, paths in starting["destinations"].items():
        binding = artifact_binding(run, name)
        if binding.kind == "revision":
            continue
        expected = {}
        for raw, destination in zip(binding.paths, paths, strict=True):
            source = (staging / raw).as_posix()
            content = read_file(root, source, internal=True)
            digest = sha256(content).hexdigest()
            if name in generated and digest != claims[name].files[source]:
                raise ArtifactError(f"Staged artifact {name!r} differs from the trusted result")
            if binding.reuse_original:
                original = starting["reused_originals"][name][raw]
                if digest != original or sha256(read_file(root, raw)).hexdigest() != original:
                    raise ArtifactError(f"Original artifact {name!r} changed after the attempt started")
            inspect_path(root, destination, internal=True, fresh=True)
            expected[destination] = digest
            sources[destination] = (content, digest)
        outputs[name] = asdict(ArtifactEvidence("files", files=expected))
    for name in sorted(REPORTS.intersection(outputs)):
        findings = REPORT_FINDINGS[name]
        [report_path] = outputs[name]["files"]
        [findings_path] = outputs[findings]["files"]
        validate_report_pair(
            strict_report_json(sources[report_path][0]), sources[findings_path][0], name, stage.id, attempt_id,
            starting["inputs"]["integrated-revision"]["revision"], run_id=run.id, iteration=run.iteration,
        )
    for revision in revisions.values():
        git.retain(run.id, revision)
    for destination, (content, digest) in sources.items():
        publish_new_file(root, Path(destination), content)
        verify_file(root, destination, digest)
    return outputs


def completion_evidence(
    run: RunSnapshot, stage: PlannedStage, started: Mapping, revisions: Mapping[str, str],
    *, check_checkout: bool = True,
) -> dict[str, dict]:
    require_untracked_artifact_storage(run.project_root)
    git = GitRevisions(run.project_root)
    inputs = resolve_inputs(run, stage, git, check_checkout=check_checkout)
    if {name: asdict(item) for name, item in inputs.items()} != started["inputs"]:
        raise ArtifactError(f"Inputs for {stage.id!r} changed after the attempt started")
    verify_original_index(run, started["originals"])
    if started["checkout"] is not None:
        git.verify_retained(run.id, started["checkout"])
        if check_checkout and git.head() != started["checkout"]:
            raise ArtifactError(f"Checkout for {stage.id!r} changed after the attempt started")
    if stage.id == "quality-gate" and quality_defects(run, inputs):
        raise ArtifactError("A passing Quality Gate cannot bind actionable defects")
    outputs = capture_outputs(run, stage, revisions, started["destinations"])
    if check_checkout and "integrated-revision" in revisions:
        verify_checkout(git, "integrated-revision", revisions["integrated-revision"])
    return outputs


def verify_sealed_publication(run, stage, attempt_id, started, *, check_checkout: bool) -> None:
    from .reviewer import verify_review_publication
    from .trusted_import import verify_sealed_capture

    seal = started["artifact_publication"]
    captured = verify_sealed_capture(run, stage, attempt_id, started, seal, check_checkout=check_checkout)
    if stage.output_contract == REVIEW_RESPONSE:
        verify_review_publication(stage, attempt_id, started, seal)
    else:
        for name in sorted(REPORTS.intersection(stage.outputs)):
            [report_path] = started["destinations"][name]
            [findings_path] = started["destinations"][REPORT_FINDINGS[name]]
            validate_report_pair(
                strict_report_json(captured[report_path]), captured[findings_path], name, stage.id, attempt_id,
                started["inputs"]["integrated-revision"]["revision"], run_id=seal["run_id"], iteration=seal["iteration"],
            )


def verify_saved_production(run: RunSnapshot, stage: PlannedStage) -> None:
    from . import attempt_artifacts

    record = run.stages[stage.id]
    saved = record.evidence
    require_untracked_artifact_storage(run.project_root)
    if stage.kind == "agent" and not attempt_artifacts.verified_worker_effects(
        saved["dispatch"]["worker"], run.id, stage.id, record.attempt_id, saved["execution"],
    ):
        raise ArtifactError("Agent publication requires verified worker effects")
    verify_original_index(run, saved["originals"])
    if saved["checkout"] is not None:
        GitRevisions(run.project_root).verify_retained(run.id, saved["checkout"])
    verify_original_index(run, saved["artifacts"])
    verify_production(run, stage, record.attempt_id, saved, saved["artifacts"])
    if stage.kind == "agent":
        verify_sealed_publication(run, stage, record.attempt_id, saved, check_checkout=False)


def verify_production(
    run: RunSnapshot, stage: PlannedStage, attempt_id: str, started: Mapping[str, object],
    outputs: Mapping[str, dict],
) -> None:
    reports = REPORTS.intersection(outputs)
    if reports:
        revision = started["inputs"].get("integrated-revision", {}).get("revision")
        for name in sorted(reports):
            _read_report_pair(run, outputs, name, stage.id, attempt_id, revision)

"""Artifact evidence checks shared by stage execution and recovery."""

import json
import re
from collections.abc import Mapping
from dataclasses import asdict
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


REPORTS = frozenset({"test-results", "code-review-result", "design-review-result", "security-review-result"})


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
    integrated = inputs.get("integrated-revision")
    for name in sorted(REPORTS.intersection(inputs)):
        saved_report_passed(run, name, inputs[name], integrated.revision if integrated else None)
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


def report_template(artifact: str, stage_id: str, attempt_id: str, revision: str) -> dict[str, str | bool]:
    return {
        "artifact_id": artifact,
        "stage_id": stage_id,
        "attempt_id": attempt_id,
        "revision": revision,
        "passed": False,
    }


def verify_report(
    run: RunSnapshot, artifact: str, files: Mapping[str, str] | None, stage_id: str,
    attempt_id: str | None, revision: str | None,
) -> bool:
    if not files or len(files) != 1 or not attempt_id or not revision:
        raise ArtifactError(f"Report {artifact!r} requires file, attempt and integrated revision evidence")
    [(path, digest)] = files.items()
    content = verify_file(run.project_root, path, digest)
    return _report_passed(content, artifact, stage_id, attempt_id, revision)


def _report_passed(content: bytes, artifact: str, stage_id: str, attempt_id: str, revision: str) -> bool:
    try:
        report = json.loads(content)
    except (OSError, ValueError, RecursionError) as exc:
        raise ArtifactError(f"Cannot read report {artifact!r}: {exc}") from exc
    expected = report_template(artifact, stage_id, attempt_id, revision)
    if not isinstance(report, dict) or report.keys() != expected.keys() or any(
        report.get(key) != value for key, value in expected.items() if key != "passed"
    ):
        raise ArtifactError(f"Report {artifact!r} has a mismatched artifact, producer, attempt or revision")
    if type(report.get("passed")) is not bool:
        raise ArtifactError(f"Report {artifact!r} requires a boolean passed result")
    return report["passed"]


def saved_report_passed(run: RunSnapshot, artifact: str, evidence: ArtifactEvidence, revision: str | None) -> bool:
    producer = _producer(run, artifact)
    if producer is None:
        raise ArtifactError(f"Report {artifact!r} has no producer in the saved plan")
    record = run.stages[producer.id]
    produced_revision = record.evidence["inputs"].get("integrated-revision", {}).get("revision")
    if revision is not None and produced_revision != revision:
        raise ArtifactError(f"Report {artifact!r} was not produced against the integrated revision")
    return verify_report(run, artifact, evidence.files, producer.id, record.attempt_id, produced_revision)


def prepare_outputs(
    run: RunSnapshot, stage: PlannedStage, inputs: Mapping[str, ArtifactEvidence], attempt_id: str,
) -> tuple[dict[str, tuple[Path, ...]], dict[str, list[str]]]:
    from .trusted_import import source_binding

    generated = set(stage.outputs)
    validate_templates(run.artifact_mapping, generated)
    if REPORTS.intersection(stage.outputs):
        for name in REPORTS.intersection(stage.outputs):
            artifact_binding(run, name).require_generated_file(name)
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
            if name in REPORTS:
                revision = starting["inputs"]["integrated-revision"]["revision"]
                _report_passed(content, name, stage.id, attempt_id, revision)
            inspect_path(root, destination, internal=True, fresh=True)
            expected[destination] = digest
            sources[destination] = (content, digest)
        outputs[name] = asdict(ArtifactEvidence("files", files=expected))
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
    current_inputs = {
        name: asdict(item) for name, item in resolve_inputs(run, stage, git, check_checkout=check_checkout).items()
    }
    if current_inputs != started["inputs"]:
        raise ArtifactError(f"Inputs for {stage.id!r} changed after the attempt started")
    verify_original_index(run, started["originals"])
    if started["checkout"] is not None:
        git.verify_retained(run.id, started["checkout"])
        if check_checkout and git.head() != started["checkout"]:
            raise ArtifactError(f"Checkout for {stage.id!r} changed after the attempt started")
    outputs = capture_outputs(run, stage, revisions, started["destinations"])
    if check_checkout and "integrated-revision" in revisions:
        verify_checkout(git, "integrated-revision", revisions["integrated-revision"])
    return outputs


def verify_sealed_publication(run, stage, attempt_id, started, *, check_checkout: bool) -> None:
    from .reviewer import verify_review_publication
    from .trusted_import import verify_sealed_capture

    seal = started["artifact_publication"]
    verify_sealed_capture(run, stage, attempt_id, started, seal, check_checkout=check_checkout)
    if stage.output_contract == REVIEW_RESPONSE:
        verify_review_publication(stage, attempt_id, started, seal)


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
            verify_report(run, name, outputs[name]["files"], stage.id, attempt_id, revision)

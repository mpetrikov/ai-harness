"""Advance one saved SDLC stage under the project execution lock."""

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

from .approval_evidence import ApprovalReview
from . import attempt_artifacts
from .artifacts import ArtifactError, ArtifactEvidence
from .effect_evidence import PhaseJournalError
from .execution import AdapterTimeoutValidation, ExecutionAdapter, ExecutionRequest, ExecutionStatus, execution_evidence
from .reviewer import response_template
from .run_state import (
    InterruptedAttemptError,
    PlannedStage,
    ProjectBusyError,
    RunExecution,
    RunSnapshot,
    RunStateError,
    RunStore,
    StageStatus,
    operator_identity,
    review_approval,
)
from .stage_evidence import REPORTS, REPORT_DECISION_INSTRUCTIONS, artifact_binding, report_template
from .workflow import REVIEW_RESPONSE, SDLC_CONTRACT


class AdvanceStatus(StrEnum):
    COMPLETED = "completed"
    RUN_COMPLETE = "run_complete"
    WAITING_APPROVAL = "waiting_approval"
    BLOCKED = "blocked"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    INTERRUPTED = "interrupted"
    BUSY = "busy"


@dataclass(frozen=True)
class AdvanceResult:
    status: AdvanceStatus
    stage_id: str | None = None
    attempt_id: str | None = None
    diagnostics: str = ""
    approval: "ApprovalReview | None" = None


@dataclass(frozen=True)
class CheckContext:
    run: RunSnapshot
    attempt_id: str
    inputs: Mapping[str, ArtifactEvidence]
    output_paths: Mapping[str, tuple[Path, ...]]

    @property
    def project_root(self) -> Path:
        return self.run.project_root


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    diagnostics: str = ""
    revisions: Mapping[str, str] = field(default_factory=dict)
    published: Mapping[str, ArtifactEvidence] = field(default_factory=dict)
    product_defects: tuple[str, ...] = ()


CheckHandler = Callable[[CheckContext], CheckResult]


class SequentialOrchestrator:
    def __init__(
        self,
        store: RunStore,
        adapter: ExecutionAdapter,
        *,
        checks: Mapping[str, CheckHandler] | None = None,
    ):
        self.store = store
        self.adapter = adapter
        self.checks = dict(checks or {})

    def advance(self, run_id: str, *, timeout_seconds: float = 60) -> AdvanceResult:
        try:
            valid_timeout = (
                type(timeout_seconds) in (int, float) and timeout_seconds > 0 and math.isfinite(timeout_seconds)
            )
        except OverflowError:
            valid_timeout = False
        if not valid_timeout:
            return AdvanceResult(AdvanceStatus.BLOCKED, diagnostics="Timeout must be positive and finite")
        try:
            with self.store.execution(run_id) as execution:
                return self._advance(execution, timeout_seconds)
        except ProjectBusyError as exc:
            return AdvanceResult(AdvanceStatus.BUSY, diagnostics=str(exc))
        except InterruptedAttemptError as exc:
            return AdvanceResult(AdvanceStatus.INTERRUPTED, diagnostics=str(exc))
        except RunStateError as exc:
            return AdvanceResult(AdvanceStatus.BLOCKED, diagnostics=str(exc))

    def _advance(self, execution: RunExecution, timeout: float) -> AdvanceResult:
        run = execution.snapshot
        stage = run.next_stage()
        if stage is None:
            try:
                execution.verify_gates(None)
            except ArtifactError as exc:
                return AdvanceResult(AdvanceStatus.BLOCKED, diagnostics=str(exc))
            return AdvanceResult(AdvanceStatus.RUN_COMPLETE)
        record = run.stages[stage.id]
        if record.status is StageStatus.REJECTED:
            return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics="Human approval was rejected")
        if record.status is not StageStatus.PENDING:
            reason = record.evidence.get("diagnostics", "")
            return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, record.attempt_id,
                                 f"Previous attempt is {record.status}. {reason}".rstrip())
        handler = self.checks.get(stage.check_id or stage.id) if stage.kind == "deterministic_gate" else None
        if stage.kind == "deterministic_gate":
            if handler is None:
                return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics="No trusted check handler configured")
            if run.workflow_contract == SDLC_CONTRACT:
                from .checks import trusted_sdlc_check

                if handler is not trusted_sdlc_check(stage.check_id):
                    return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics="Substituted SDLC check handler")

        if stage.kind == "agent" and isinstance(self.adapter, AdapterTimeoutValidation):
            try:
                self.adapter.validate_timeout(timeout)
            except ValueError as exc:
                return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics=str(exc))

        if stage.kind == "agent" and not attempt_artifacts.admitted_worker_identity(self.adapter):
            return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics="Restricted worker qualification is required")

        try:
            if stage.kind == "approval":
                return AdvanceResult(
                    AdvanceStatus.WAITING_APPROVAL, stage.id, diagnostics="Human approval is required",
                    approval=execution.review_approval(stage),
                )
            attempt_id = execution.start(stage.id)
        except ArtifactError as exc:
            return AdvanceResult(AdvanceStatus.BLOCKED, stage.id, diagnostics=str(exc))

        inputs = execution.inputs
        paths = execution.output_paths
        evidence: dict[str, object] = {}
        revisions: Mapping[str, str] = {}
        diagnostics = ""
        published: Mapping[str, ArtifactEvidence] = {}
        product_defects: tuple[str, ...] = ()
        try:
            if handler is not None:
                result = handler(CheckContext(run, attempt_id, inputs, paths))
                if (
                    not isinstance(result, CheckResult) or type(result.passed) is not bool
                    or not isinstance(result.diagnostics, str)
                    or not isinstance(result.revisions, Mapping) or not isinstance(result.published, Mapping)
                    or (result.passed is False and (result.revisions or result.published))
                    or (result.product_defects and (result.passed or stage.id != "quality-gate"))
                ):
                    raise ArtifactError("Invalid deterministic check result")
                status = AdvanceStatus.COMPLETED if result.passed is True else AdvanceStatus.FAILED
                diagnostics = result.diagnostics
                revisions = result.revisions
                published = result.published
                product_defects = result.product_defects
            else:
                assert stage.role is not None
                request = ExecutionRequest(
                    stage.role, _prompt(run, stage, attempt_id, execution.originals, paths), run.project_root, timeout,
                )
                result = execution._dispatch_agent(self.adapter, request)
                evidence["execution"] = execution_evidence(result)
                diagnostics = result.diagnostics
                if result.status is ExecutionStatus.SUCCESS:
                    if stage.output_contract == REVIEW_RESPONSE:
                        execution._seal_agent()
                    status = AdvanceStatus.COMPLETED
                elif result.status is ExecutionStatus.TIMEOUT:
                    status = AdvanceStatus.TIMED_OUT
                else:
                    status = AdvanceStatus.FAILED
                    diagnostics = diagnostics or result.status.value
        except ArtifactError as exc:
            status = AdvanceStatus.FAILED
            if "execution" in evidence:
                evidence["completion_error"] = str(exc)
                diagnostics = "\n".join(filter(None, (diagnostics, str(exc))))
            else:
                diagnostics = str(exc)
        except Exception as exc:
            # The state remains in progress because external side effects are unknown.
            return AdvanceResult(AdvanceStatus.INTERRUPTED, stage.id, attempt_id, f"Attempt outcome is unknown: {exc}")

        evidence["diagnostics"] = diagnostics
        persisted = {
            AdvanceStatus.COMPLETED: StageStatus.SUCCEEDED,
            AdvanceStatus.TIMED_OUT: StageStatus.TIMED_OUT,
        }.get(status, StageStatus.FAILED)
        try:
            try:
                if status is AdvanceStatus.COMPLETED and handler is not None:
                    execution._record_gate_pass(revisions, published)
                if product_defects:
                    execution._record_gate_negative()
                if status is AdvanceStatus.COMPLETED and stage.kind == "agent" and not execution.has_publication:
                    execution._seal_agent()
                execution.finish(persisted, evidence)
            except ArtifactError as exc:
                if execution.has_publication or execution.has_negative_gate:
                    return AdvanceResult(AdvanceStatus.INTERRUPTED, stage.id, attempt_id, str(exc))
                status = AdvanceStatus.BLOCKED
                diagnostics = "\n".join(filter(None, (diagnostics, str(exc))))
                evidence["diagnostics"] = diagnostics
                if "execution" in evidence:
                    evidence["completion_error"] = str(exc)
                execution.finish(StageStatus.FAILED, evidence)
        except (RunStateError, PhaseJournalError) as exc:
            return AdvanceResult(
                AdvanceStatus.INTERRUPTED, stage.id, attempt_id, f"Cannot confirm the saved attempt outcome: {exc}"
            )
        return AdvanceResult(status, stage.id, attempt_id, diagnostics)


def inspect_approval(store: RunStore, run_id: str, stage_id: str) -> ApprovalReview:
    run = store.inspect(run_id)
    for stage in run.plan:
        status = run.stages[stage.id].status
        if stage.id == stage_id and stage.kind == "approval" and status in (StageStatus.PENDING, StageStatus.SUCCEEDED):
            return review_approval(run, stage)
        if status is not StageStatus.SUCCEEDED:
            break
    raise RunStateError(f"Approval {stage_id!r} is not ready for review")


def decide_approval(
    store: RunStore, run_id: str, stage_id: str, *, approved: bool, review_id: str,
) -> dict[str, object]:
    with store.execution(run_id) as execution:
        return execution.record_approval(
            stage_id, approved=approved, operator=operator_identity(), review_id=review_id,
        )


def _prompt(
    run: RunSnapshot, stage: PlannedStage, attempt_id: str, inputs: Mapping[str, ArtifactEvidence],
    paths: Mapping[str, tuple[Path, ...]],
) -> str:
    from .trusted_import import source_binding

    data = {
        "stage": stage.id,
        "change_references": run.change_refs,
        "original_inputs": {name: item.reference() for name, item in inputs.items()},
    }
    if stage.output_contract == REVIEW_RESPONSE:
        revision = inputs["integrated-revision"].revision
        assert revision is not None
        data["review_response"] = response_template(stage.id, attempt_id, revision, run_id=run.id, iteration=run.iteration)
        return (
            "Perform only the named SDLC review. Read the original inputs and use the recorded revision. "
            "Use read-only inspection. Return exactly one JSON object as your entire response, using the "
            "two artifact IDs in review_response as its keys. Replace the findings value with nonempty "
            "Markdown, including any blockers or limits. Preserve the result identity fields. "
            + REPORT_DECISION_INSTRUCTIONS
            + "Harness publishes both files. "
            "Do not write files, include destination paths, approve gates, or start a later stage.\n\n"
            + json.dumps(data, ensure_ascii=False, indent=2)
        )
    generated, originals, sources = {}, {}, {}
    for name, files in paths.items():
        binding = artifact_binding(run, name)
        if binding.paths and source_binding(run, stage, name, binding.paths[0]):
            sources[name] = [f"/work/source/{raw}" for raw in binding.paths]
        else:
            outputs = originals if binding.reuse_original else generated
            outputs[name] = [path.relative_to(run.project_root).as_posix() for path in files]
    data["expected_file_outputs"] = generated
    source_instructions = ""
    if sources:
        data["source_tree_outputs"] = sources
        source_instructions = (
            "Keep source and test files under /work/source at the listed source_tree_outputs paths. "
            "Write generated reports separately. Do not copy source or tests into the report output directory. "
        )
    if originals:
        data["reused_original_outputs"] = originals
    report_instructions = ""
    if report_names := REPORTS.intersection(generated):
        revision = inputs["integrated-revision"].revision
        assert revision is not None
        data["json_reports"] = [
            {"path": generated[name][0], "template": report_template(
                name, stage.id, attempt_id, revision, run_id=run.id, iteration=run.iteration,
            )}
            for name in sorted(report_names)
        ]
        report_instructions = (
            "For each entry in json_reports, write its template as a JSON object at the given path. "
            "Keep the identity fields exactly as supplied. Write nonempty findings at the path "
            "listed for findings_artifact_id in expected_file_outputs. "
            + REPORT_DECISION_INSTRUCTIONS
        )
    return (
        "Perform only the named SDLC stage in this project. Read the original inputs at the listed "
        "project-relative paths and use any recorded Git revisions. Write the expected file outputs. "
        "Preserve any reused originals exactly as provided. "
        + source_instructions
        + report_instructions
        + "Report blockers to the operator. Do not approve gates or start a later stage.\n\n"
        + json.dumps(data, ensure_ascii=False, indent=2)
    )

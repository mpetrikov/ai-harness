"""Version 1 evidence for the boundaries of a supervised agent attempt."""

import json
import re
from contextvars import ContextVar
from collections.abc import Mapping
from enum import StrEnum
from hashlib import sha256
from uuid import uuid4

from .execution import ExecutionStatus


# The restricted worker records the exact result object after verified closure.
# The adapter uses it only during the synchronous invocation that produced it.
restricted_returns: ContextVar[list[tuple[str, object]] | None] = ContextVar(
    "restricted_returns", default=None,
)


class Phase(StrEnum):
    WORKER_COMPLETION = "worker_completion"
    PREFLIGHT = "preflight"
    PROMPT = "prompt"
    PUBLICATION = "publication"


class Fact(StrEnum):
    PRECALL_TIMEOUT = "precall_timeout"
    PRECALL_TEMPORARY_FAILURE = "precall_temporary_failure"
    PRECALL_REJECTED = "precall_rejected"
    CLI_RETURN = "cli_return"
    INVOCATION_ERROR = "invocation_error"
    RESTRICTED_RETURN = "restricted_return"
    NO_INVOCATION = "no_invocation"
    CLOSED_PREFLIGHT = "closed_preflight"
    ADAPTER_RESULT = "adapter_result"
    VERIFIED_COMPLETION = "verified_completion"
    MALFORMED_REVIEW = "malformed_review"
    PUBLICATION_FAILED = "publication_failed"
    PUBLICATION_SEALED = "publication_sealed"


class FailureKind(StrEnum):
    TERMINAL = "terminal"
    TECHNICAL = "technical"
    PRODUCT = "product"


class PhaseJournalError(Exception):
    """The runner could not durably record an execution boundary."""


_DOMAINS = ("worker_processes", "local_staged_source_and_files", "provider_operation", "external_release")
_NO_START = {Fact.PRECALL_TIMEOUT, Fact.PRECALL_TEMPORARY_FAILURE, Fact.PRECALL_REJECTED, Fact.NO_INVOCATION}
_ALLOWED = {
    Phase.PREFLIGHT: {Fact.PRECALL_TIMEOUT, Fact.PRECALL_TEMPORARY_FAILURE, Fact.PRECALL_REJECTED, Fact.CLI_RETURN,
                      Fact.INVOCATION_ERROR, Fact.RESTRICTED_RETURN},
    Phase.PROMPT: {Fact.PRECALL_TIMEOUT, Fact.CLI_RETURN, Fact.INVOCATION_ERROR, Fact.RESTRICTED_RETURN},
    Phase.WORKER_COMPLETION: {
        Fact.NO_INVOCATION, Fact.CLOSED_PREFLIGHT, Fact.ADAPTER_RESULT, Fact.VERIFIED_COMPLETION,
    },
    Phase.PUBLICATION: {Fact.MALFORMED_REVIEW, Fact.PUBLICATION_FAILED, Fact.PUBLICATION_SEALED},
}
_DIGEST_FACTS = {
    Fact.NO_INVOCATION, Fact.CLOSED_PREFLIGHT, Fact.ADAPTER_RESULT, Fact.VERIFIED_COMPLETION, Fact.PUBLICATION_SEALED,
}
_PRECALL_STATUSES = {
    Fact.PRECALL_TIMEOUT: {ExecutionStatus.TIMEOUT},
    Fact.PRECALL_TEMPORARY_FAILURE: {ExecutionStatus.LAUNCH_FAILURE},
    Fact.PRECALL_REJECTED: {ExecutionStatus.INVALID_REQUEST, ExecutionStatus.LAUNCH_FAILURE},
}


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def intent(run: str, stage: str, iteration: int, attempt: str, phase: Phase) -> dict:
    return {
        "version": 1, "run_id": run, "stage_id": stage, "iteration": iteration,
        "attempt_id": attempt, "operation": uuid4().hex, "phase": phase.value,
    }


def observation(start: dict, fact: Fact, verifier: str, terminal_digest: str | None) -> dict:
    dispatch = "unknown"
    domains = dict.fromkeys(_DOMAINS, "unknown")
    if fact in _NO_START:
        dispatch = "excluded"
        domains = dict.fromkeys(_DOMAINS, "excluded")
    elif fact in {Fact.RESTRICTED_RETURN, Fact.CLOSED_PREFLIGHT}:
        dispatch = "started"
        domains = dict(zip(_DOMAINS, ("settled", "settled", "excluded", "excluded")))
    elif fact is Fact.VERIFIED_COMPLETION:
        dispatch = "started"
        domains = dict.fromkeys(_DOMAINS, "settled")
    elif fact in _ALLOWED[Phase.PUBLICATION]:
        dispatch = "started" if fact is not Fact.MALFORMED_REVIEW else "excluded"
        domains = dict.fromkeys(_DOMAINS, "excluded")
        domains["local_staged_source_and_files"] = {
            Fact.MALFORMED_REVIEW: "excluded",
            Fact.PUBLICATION_FAILED: "unknown",
            Fact.PUBLICATION_SEALED: "settled",
        }[fact]
    return {**start, "dispatch": dispatch, "domains": domains, "verifier": verifier,
            "terminal_evidence": {"kind": fact.value, "digest": terminal_digest}}


def _fact(phases: Mapping, phase: Phase) -> str | None:
    return phases.get(phase, {}).get("observation", {}).get("terminal_evidence", {}).get("kind")


def completion_failure_fact(phases: Mapping) -> Fact:
    if Phase.PROMPT in phases and _fact(phases, Phase.PROMPT) not in _NO_START:
        return Fact.ADAPTER_RESULT
    preflight = _fact(phases, Phase.PREFLIGHT)
    if preflight in _NO_START:
        return Fact.NO_INVOCATION
    if preflight == Fact.RESTRICTED_RETURN:
        return Fact.CLOSED_PREFLIGHT
    return Fact.ADAPTER_RESULT


def _known(entry: Mapping) -> bool:
    return bool(entry.get("observation")) and "unknown" not in entry["observation"]["domains"].values()


def invocations_verified(phases: Mapping) -> bool:
    if Phase.PREFLIGHT not in phases:
        return True  # Other qualified backends use the existing bound completion verifier.
    return all(_fact(phases, phase) == Fact.RESTRICTED_RETURN for phase in (Phase.PREFLIGHT, Phase.PROMPT))


def all_effects_known(phases: Mapping) -> bool:
    return Phase.PREFLIGHT in phases and all(_known(entry) for entry in phases.values())


def clearance(attempt: str, evidence: Mapping, operation: str) -> dict:
    """Derive a versioned clearance from durable runner evidence."""
    if "dispatch" not in evidence and operation == attempt:
        # Every external invocation requires a preceding dispatch record.
        return {"version": 1, "operation": operation, "verifier": "runner-v1", "observations": {}}

    phases = evidence.get("phases", {})
    completion = phases.get(Phase.WORKER_COMPLETION)
    if completion is None or completion["intent"]["operation"] != operation:
        raise ValueError("Clearance operation differs from the held attempt")
    invocations = {phase: phases[phase] for phase in (Phase.PREFLIGHT, Phase.PROMPT) if phase in phases}
    if Phase.PREFLIGHT not in invocations or not all(_known(entry) for entry in invocations.values()):
        raise ValueError("Invocation effects remain unverified")
    # OpenCode records each invocation before the call. Their attributable
    # closure settles the enclosing worker operation even if its return was lost.
    return {
        "version": 1, "operation": operation, "verifier": "runner-v1",
        "observations": {entry["intent"]["operation"]: digest(entry["observation"])
                         for entry in invocations.values()},
    }


def clearance_closes_hold(evidence: Mapping) -> bool:
    phases = evidence.get("phases", {})
    publication = phases.get(Phase.PUBLICATION)
    if _fact(phases, Phase.PUBLICATION) == Fact.MALFORMED_REVIEW:
        # A stopped prefix may have the observation but lack the response
        # needed to verify that publication could not have started.
        return "execution" in evidence
    return publication is None or _known(publication)


def _has_prompt_response(execution: Mapping) -> bool:
    return execution["text"] != "" or any(
        execution[key] is not None for key in ("session_id", "actual_model", "token_usage", "cost")
    )


def _matches_prompt_result(prompt: str, execution: Mapping) -> bool:
    status, exit_code = execution["status"], execution["exit_code"]
    if prompt == Fact.INVOCATION_ERROR:
        # The exception path either preserves attributable partial output or
        # reports a launch failure before any response was available.
        return exit_code is None and (
            status in {ExecutionStatus.TIMEOUT, ExecutionStatus.EXECUTION_FAILURE}
            or (status == ExecutionStatus.LAUNCH_FAILURE and not _has_prompt_response(execution))
        )
    # Both return facts come from a CompletedProcess. A deadline after it
    # returns still preserves the exit code and any usable response events.
    return exit_code is not None and (
        status in {ExecutionStatus.TIMEOUT, ExecutionStatus.EXECUTION_FAILURE}
        or (exit_code == 0 and status in {ExecutionStatus.SUCCESS, ExecutionStatus.INVALID_RESPONSE})
    )


def _matches_pre_prompt_result(phases: Mapping, execution: Mapping) -> bool:
    prompt = _fact(phases, Phase.PROMPT)
    if _has_prompt_response(execution):
        return False

    preflight = _fact(phases, Phase.PREFLIGHT)
    status, exit_code = execution["status"], execution["exit_code"]
    expected = _PRECALL_STATUSES.get(prompt or preflight)
    if expected is not None:
        return status in expected and exit_code is None
    if preflight == Fact.INVOCATION_ERROR:
        return exit_code is None and status in {
            ExecutionStatus.TIMEOUT, ExecutionStatus.LAUNCH_FAILURE, ExecutionStatus.EXECUTION_FAILURE,
        }
    # A returned listing can supply its own exit code. A later deadline or
    # executable/workspace recheck can fail before there is a prompt intent.
    if status == ExecutionStatus.EXECUTION_FAILURE:
        return exit_code not in (None, 0)
    if status in {ExecutionStatus.INVALID_RESPONSE, ExecutionStatus.ROLE_UNAVAILABLE}:
        return exit_code == 0
    return status in {ExecutionStatus.TIMEOUT, ExecutionStatus.LAUNCH_FAILURE} and exit_code is None


def validate_attempt_result(phases: Mapping, execution: Mapping | None, *, inputs: Mapping) -> None:
    """Check the available result against the bound invocation and publication facts."""
    completion = _fact(phases, Phase.WORKER_COMPLETION)
    if execution is None:
        if completion is not None:
            raise ValueError("Outcome requires its observed execution result")
        return
    if not links_to(phases, Phase.WORKER_COMPLETION, execution):
        raise ValueError("Outcome differs from its bound worker completion observation")
    if completion == Fact.VERIFIED_COMPLETION and execution["status"] != ExecutionStatus.SUCCESS:
        raise ValueError("Verified completion requires successful execution")
    if Phase.PREFLIGHT in phases:
        prompt = _fact(phases, Phase.PROMPT)
        if prompt is not None and prompt != Fact.PRECALL_TIMEOUT:
            if not _matches_prompt_result(prompt, execution):
                raise ValueError("Execution result conflicts with the prompt phase observation")
        elif not _matches_pre_prompt_result(phases, execution):
            raise ValueError("Execution result conflicts with the pre-call phase observation")
    if _fact(phases, Phase.PUBLICATION) == Fact.MALFORMED_REVIEW:
        from .reviewer import MalformedReviewResponse, review_response_bytes

        publication = phases[Phase.PUBLICATION]["intent"]
        revision = inputs.get("integrated-revision", {}).get("revision")
        if not isinstance(revision, str):
            raise ValueError("Malformed review requires a bound integrated revision")
        try:
            review_response_bytes(
                execution["text"], publication["stage_id"], publication["attempt_id"], revision,
                run_id=publication["run_id"], iteration=publication["iteration"],
            )
        except MalformedReviewResponse:
            return
        raise ValueError("Valid reviewer response conflicts with the malformed review observation")


def permits_retry(phases: Mapping, *, controlled_review: bool) -> bool:
    """Check safe repetition using the phase evidence already admitted by replay."""
    if not all_effects_known(phases):
        return False
    for phase in (Phase.PREFLIGHT, Phase.PROMPT):
        if phase in phases:
            domains = phases[phase]["observation"]["domains"]
            if any(domains[name] != "excluded" for name in ("provider_operation", "external_release")):
                return False
    completion = _fact(phases, Phase.WORKER_COMPLETION)
    if Phase.PUBLICATION in phases:
        # Only this controlled-review rejection is proven to precede any
        # publication writes. Terminal import alone is no restoration proof.
        return (controlled_review and _fact(phases, Phase.PUBLICATION) == Fact.MALFORMED_REVIEW
                and completion == Fact.VERIFIED_COMPLETION)
    if completion == Fact.NO_INVOCATION:
        return _fact(phases, Phase.PREFLIGHT) in {Fact.PRECALL_TIMEOUT, Fact.PRECALL_TEMPORARY_FAILURE}
    return completion == Fact.CLOSED_PREFLIGHT


def failure_kind(phases: Mapping, result: Mapping) -> FailureKind:
    if _fact(phases, Phase.PUBLICATION) in {Fact.MALFORMED_REVIEW, Fact.PUBLICATION_FAILED}:
        return FailureKind.TECHNICAL
    execution = result.get("execution", {})
    if (execution.get("status") in {"execution_failure", "invalid_response", "timeout"}
            or (execution.get("status") == "launch_failure"
                and _fact(phases, Phase.PREFLIGHT) == Fact.PRECALL_TEMPORARY_FAILURE)):
        return FailureKind.TECHNICAL
    return FailureKind.TERMINAL


def links_to(phases: Mapping, phase: Phase, value: object) -> bool:
    proof = phases.get(phase, {}).get("observation", {}).get("terminal_evidence", {})
    return proof.get("digest") == digest(value)


def apply_record(
    phases: Mapping, payload: dict, *, observed: bool, binding: tuple, dispatch: Mapping,
) -> dict:
    """Validate a record against its preceding intent and exact attempt."""
    run, stage, iteration, attempt = binding
    phase = Phase(payload.get("phase"))
    operation = payload.get("operation")
    if (type(payload.get("version")) is not int or payload["version"] != 1
            or type(payload.get("iteration")) is not int
            or (payload.get("run_id"), payload.get("stage_id"), payload["iteration"],
                payload.get("attempt_id")) != (run, stage, iteration, attempt)
            or not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation)):
        raise ValueError("Invalid phase record binding")
    if not observed:
        if (set(payload) != {"version", "run_id", "stage_id", "iteration", "attempt_id", "operation", "phase"}
                or phase in phases or any(entry["intent"]["operation"] == operation for entry in phases.values())
                or (phase is Phase.WORKER_COMPLETION and phases)
                or (phase in {Phase.PREFLIGHT, Phase.PROMPT} and (
                    Phase.WORKER_COMPLETION not in phases or _fact(phases, Phase.WORKER_COMPLETION) is not None
                ))
                or (phase is Phase.PROMPT and _fact(phases, Phase.PREFLIGHT) not in {
                    Fact.CLI_RETURN, Fact.RESTRICTED_RETURN,
                })
                or (phase is Phase.PUBLICATION and _fact(phases, Phase.WORKER_COMPLETION) != Fact.VERIFIED_COMPLETION)):
            raise ValueError("Invalid phase intent order or operation")
        return {**phases, phase: {"intent": payload}}
    current = phases.get(phase)
    proof = payload.get("terminal_evidence")
    if current is None or "observation" in current or not isinstance(proof, dict):
        raise ValueError("Effect observation requires an unobserved intent")
    fact = Fact(proof.get("kind"))
    link = proof.get("digest")
    verifier = dispatch["worker"] if fact in {Fact.RESTRICTED_RETURN, Fact.VERIFIED_COMPLETION} else "runner-v1"
    if (fact not in _ALLOWED[phase]
            or (fact in _DIGEST_FACTS and (not isinstance(link, str) or not re.fullmatch(r"[0-9a-f]{64}", link)))
            or (fact not in _DIGEST_FACTS and link is not None)
            or (phase is Phase.WORKER_COMPLETION and any(
                p in phases and not _fact(phases, p) for p in (Phase.PREFLIGHT, Phase.PROMPT)
            ))
            or (fact in {Fact.NO_INVOCATION, Fact.CLOSED_PREFLIGHT} and fact != completion_failure_fact(phases))
            or payload != observation(current["intent"], fact, verifier, link)):
        raise ValueError("Invalid phase observation or verifier evidence")
    if fact is Fact.MALFORMED_REVIEW and dispatch["acquisition"] != "controlled-review":
        raise ValueError("Malformed review requires controlled review acquisition")
    if fact is Fact.VERIFIED_COMPLETION and not invocations_verified(phases):
        raise ValueError("Verified completion requires verified invocations")
    return {**phases, phase: {**current, "observation": payload}}

"""Fixed supervised plan authority shared by creation and reload."""

import re
from graphlib import CycleError, TopologicalSorter
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path, PurePosixPath

from .artifacts import ArtifactBinding, GitRevisions
from .attempt_artifacts import canonical_path
from .planning import Plan, effective_scope
from .workflow import GENERIC_CONTRACT, REVIEW_RESPONSE, SDLC_CONTRACT, STAGE_TYPES, Stage, load_workflow, validate_output_contract


@dataclass(frozen=True)
class PlannedStage:
    id: str
    kind: str
    role: str | None
    dependencies: tuple[str, ...]
    required_artifacts: tuple[str, ...]
    outputs: tuple[str, ...]
    modifies_source: bool
    output_contract: str | None = None
    check_id: str | None = None


@dataclass(frozen=True)
class PlanAuthority:
    stages: tuple[PlannedStage, ...]
    skipped: tuple[str, ...]
    contract: str
    scope: tuple[str, ...]
    baseline: str | None
    ownership: dict
    policy: dict


def strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError("expected a list of nonblank strings")
    return tuple(value)


def object_fields(value: object, expected: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() != expected:
        raise ValueError(f"expected fields {', '.join(sorted(expected))}")
    return value


def _unique_strings(value: object) -> tuple[str, ...]:
    result = strings(value)
    if len(result) != len(set(result)):
        raise ValueError("duplicate declaration")
    return result


def _read_stage(value: object) -> Stage:
    raw = object_fields(value, {field.name for field in fields(Stage)})
    stage_id, kind, role = raw["id"], raw["kind"], raw["role"]
    if not isinstance(stage_id, str) or not stage_id.strip() or type(kind) is not str or kind not in STAGE_TYPES:
        raise ValueError("invalid stage ID or kind")
    if kind == "agent":
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f"missing role for {stage_id}")
    elif role is not None:
        raise ValueError(f"unexpected role for {stage_id}")
    if type(raw["modifies_source"]) is not bool or (raw["modifies_source"] and kind != "agent"):
        raise ValueError(f"invalid source access for {stage_id}")
    if not isinstance(raw["conditional_dependencies"], dict):
        raise ValueError(f"invalid conditional dependencies for {stage_id}")
    for key in ("applies_when_any", "dependencies", "required_artifacts", "outputs"):
        raw = {**raw, key: _unique_strings(raw[key])}
    conditions = raw["applies_when_any"]
    effective_scope(conditions)
    conditional = {key: _unique_strings(inputs) for key, inputs in raw["conditional_dependencies"].items()}
    if not all(isinstance(key, str) and key.strip() for key in conditional) or set(conditional) & set(raw["dependencies"]):
        raise ValueError(f"invalid conditional edges for {stage_id}")
    check = raw["check_id"]
    if check is not None and (kind != "deterministic_gate" or not isinstance(check, str) or not check.strip()):
        raise ValueError(f"invalid check identity for {stage_id}")
    validate_output_contract(stage_id, kind, role, raw["outputs"], raw["modifies_source"], raw["output_contract"])
    return Stage(**{**raw, "conditional_dependencies": conditional})


def _markers(stage: Stage) -> set[str]:
    return {
        stage.id, *(value for value in (stage.role, stage.check_id, stage.output_contract) if value),
        *stage.dependencies, *stage.conditional_dependencies, *stage.required_artifacts, *stage.outputs,
        *(name for inputs in stage.conditional_dependencies.values() for name in inputs),
    }


def _contract(declaration: object, stages: tuple[Stage, ...], shipped: tuple[Stage, ...]) -> str:
    declarations = (declaration, *(stage.workflow_contract for stage in stages))
    if any(item not in (None, GENERIC_CONTRACT, SDLC_CONTRACT) for item in declarations):
        raise ValueError("Unknown workflow contract declaration")
    reserved = set().union(*(_markers(stage) for stage in shipped))
    is_sdlc = SDLC_CONTRACT in declarations or any(_markers(stage) & reserved for stage in stages)
    if is_sdlc and GENERIC_CONTRACT in declarations:
        raise ValueError("Generic workflow declaration conflicts with reserved SDLC authority")
    return SDLC_CONTRACT if is_sdlc else GENERIC_CONTRACT


def _policy(contract: str, active: tuple[Stage, ...]) -> dict:
    writers = [stage.id for stage in active if stage.modifies_source] if contract == SDLC_CONTRACT else []
    rechecks = [stage.id for stage in active if stage.id in {
        "integration", "testing", "code-review", "design-review", "security-review",
        "quality-gate", "release", "release-approval",
    }]
    return {
        "version": 1,
        "technical_per_stage_iteration": 1,
        "technical_per_run": 8,
        "remediation_iterations": 2,
        "routes": {writer: {
            "from": "quality-gate", "requires": ["negative_gate", "original_feedback", "approved_ownership"],
            "recheck": rechecks,
        } for writer in writers},
        "clean_writer_boundary": bool(writers),
    }


def _ownership(value: object, active: tuple[Stage, ...], scope: tuple[str, ...], contract: str) -> dict:
    writers = {stage.id: stage.role for stage in active if stage.modifies_source} if contract == SDLC_CONTRACT else {}
    owners = object_fields(value, set(writers))
    paths: list[PurePosixPath] = []
    for writer, raw in owners.items():
        declaration = object_fields(raw, {"owner", "source", "tests", "operations", "approvals"})
        approvals = {"requirements-approval", "architecture-approval"}
        if writer == "frontend-implementation" and "ui-design" in scope:
            approvals.add("ux-ui-approval")
        if declaration["owner"] != writers[writer] or set(_unique_strings(declaration["approvals"])) != approvals:
            raise ValueError(f"invalid ownership authority for {writer}")
        operations = set(_unique_strings(declaration["operations"]))
        if not operations or operations - {"add", "edit", "delete"}:
            raise ValueError(f"invalid ownership operations for {writer}")
        for category in ("source", "tests"):
            declared = _unique_strings(declaration[category])
            if not declared:
                raise ValueError(f"{writer} must declare {category} ownership")
            for name in declared:
                path = PurePosixPath(name)
                if (path.is_absolute() or not path.parts or path.as_posix() != name or ".." in path.parts
                        or path.parts[0] in {".git", ".harness"} or "\\" in name or "\0" in name):
                    raise ValueError(f"invalid ownership path {name!r}")
                if any(path == other or path in other.parents or other in path.parents for other in paths):
                    raise ValueError(f"overlapping ownership path {name!r}")
                paths.append(path)
    return owners


def _fixed_plan(value: object, mapping: dict) -> PlanAuthority:
    raw = object_fields(value, {"contract", "scope", "active", "skipped", "baseline", "ownership", "policy"})
    scope = effective_scope(strings(raw["scope"]))
    if list(scope) != raw["scope"]:
        raise ValueError("plan scope is not in its effective canonical form")
    if not isinstance(raw["active"], list) or not isinstance(raw["skipped"], list):
        raise ValueError("expected active and skipped stage lists")
    active = tuple(_read_stage(stage) for stage in raw["active"])
    skipped = tuple(_read_stage(stage) for stage in raw["skipped"])
    stages = active + skipped
    ids = {stage.id for stage in stages}
    if not active or len(ids) != len(stages):
        raise ValueError("expected a nonempty plan with unique stage IDs")
    if any(not stage.applies_to(scope) for stage in active) or any(stage.applies_to(scope) for stage in skipped):
        raise ValueError("invalid active or skipped stage for effective scope")
    shipped = load_workflow()
    contract = _contract(raw["contract"], stages, shipped)
    if contract == SDLC_CONTRACT:
        declared = {stage.id: replace(stage, workflow_contract=SDLC_CONTRACT) for stage in stages}
        if declared != {stage.id: stage for stage in shipped}:
            raise ValueError("Plan does not match the current SDLC contract")
    if raw["contract"] != contract:
        raise ValueError("saved workflow contract conflicts with stage declarations")
    producers: dict[str, str] = {}
    for stage in stages:
        for output in stage.outputs:
            if output in producers:
                raise ValueError(f"duplicate producer for artifact {output!r}")
            producers[output] = stage.id
    by_id = {stage.id: stage for stage in stages}
    graph = {stage.id: (*stage.dependencies, *stage.conditional_dependencies) for stage in stages}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError("cyclic plan dependencies") from exc
    active_ids = {stage.id for stage in active}
    planned = []
    seen: set[str] = set()
    known: set[str] = set()
    for stage in stages:
        edges = {*stage.dependencies, *stage.conditional_dependencies}
        if not edges <= ids or stage.id in edges:
            raise ValueError(f"invalid dependencies for {stage.id}")
        for dependency, artifacts in stage.conditional_dependencies.items():
            for artifact in artifacts:
                if artifact in producers and artifact not in by_id[dependency].outputs:
                    raise ValueError(f"wrong conditional producer of {artifact!r} for {stage.id}")
        if stage.id not in active_ids:
            continue
        dependencies = stage.dependencies_for(active_ids)
        if not seen.issuperset(dependencies):
            raise ValueError(f"invalid forward execution order or skipped dependency for {stage.id}")
        inputs = tuple(dict.fromkeys((*stage.required_artifacts, *(
            artifact for dependency, artifacts in stage.conditional_dependencies.items()
            if dependency in active_ids for artifact in artifacts
        ))))
        for artifact in inputs:
            if artifact in producers and producers[artifact] not in dependencies:
                raise ValueError(f"missing producer edge for {artifact!r} in {stage.id}")
        known.update((*inputs, *stage.outputs))
        planned.append(PlannedStage(stage.id, stage.kind, stage.role, dependencies, inputs, stage.outputs,
                                    stage.modifies_source, stage.output_contract, stage.check_id))
        seen.add(stage.id)
    if mapping.keys() != known:
        raise ValueError(f"invalid artifact bindings (missing {sorted(known - mapping.keys())}, "
                         f"unknown {sorted(mapping.keys() - known)})")
    review_outputs = {name for stage in planned if stage.output_contract == REVIEW_RESPONSE for name in stage.outputs}
    for name, value in mapping.items():
        binding = ArtifactBinding.parse(name, value)
        if name in review_outputs:
            binding.require_generated_file(name)
        for path in binding.paths:
            try:
                canonical_path(path)
            except ValueError as exc:
                raise ValueError(f"Artifact {name!r}: {exc}") from exc
        if contract == SDLC_CONTRACT and (binding.kind == "revision") != (name in {"source-baseline", "integrated-revision"}):
            raise ValueError(f"invalid SDLC binding kind for {name!r}")
    baseline = raw["baseline"]
    if contract == SDLC_CONTRACT:
        if not isinstance(baseline, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", baseline):
            raise ValueError("SDLC requires an original source baseline commit")
    elif baseline is not None:
        raise ValueError("generic plans cannot declare SDLC baseline authority")
    expected_policy = _policy(contract, active)
    policy = object_fields(raw["policy"], set(expected_policy))
    if any(type(policy[key]) is not type(expected) or policy[key] != expected
           for key, expected in expected_policy.items()):
        raise ValueError("invalid lifecycle policy, limits or feedback routes")
    return PlanAuthority(tuple(planned), tuple(stage.id for stage in skipped), contract, scope, baseline,
                         _ownership(raw["ownership"], active, scope, contract), policy)


def encode_plan(plan: Plan, root: Path, ownership: dict, baseline: str | None) -> dict:
    if any(len(group) != 1 for group in plan.groups):
        raise ValueError("Run state requires a sequential plan")
    active = tuple(group[0] for group in plan.groups)
    contract = _contract(plan.workflow_contract, active + plan.skipped, load_workflow())
    if contract == SDLC_CONTRACT:
        git = GitRevisions(root)
        baseline = git.head() if baseline is None else git.verify(baseline)
    return {
        "contract": contract,
        "scope": list(plan.scope),
        "active": [asdict(stage) for stage in active],
        "skipped": [asdict(stage) for stage in plan.skipped],
        "baseline": baseline,
        "ownership": ownership,
        "policy": _policy(contract, active),
    }

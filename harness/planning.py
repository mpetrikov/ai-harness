"""Build an execution plan from a validated workflow without running stages."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from graphlib import TopologicalSorter

from .workflow import SCOPE_FLAGS, Stage

MODES = ("opencode", "herdr")


@dataclass(frozen=True)
class Plan:
    groups: tuple[tuple[Stage, ...], ...]
    skipped: tuple[Stage, ...]
    workflow_contract: str | None = None
    scope: tuple[str, ...] = ()


def effective_scope(scope: Collection[str]) -> tuple[str, ...]:
    if isinstance(scope, str) or any(not isinstance(flag, str) or flag not in SCOPE_FLAGS for flag in scope):
        raise ValueError(f"Unknown scope flags: {scope!r}")
    enabled = set(scope)
    if "ui-design" in enabled:
        enabled.add("frontend")
    return tuple(flag for flag in SCOPE_FLAGS if flag in enabled)


def build_plan(stages: Iterable[Stage], mode: str, scope: Collection[str] = ()) -> Plan:
    if mode not in MODES:
        raise ValueError(f"Unknown execution mode '{mode}'. Choose from {', '.join(MODES)}")
    scope = effective_scope(scope)

    stages = tuple(stages)
    declarations = {stage.workflow_contract for stage in stages if stage.workflow_contract is not None}
    if len(declarations) > 1:
        raise ValueError("Conflicting workflow contract declarations")

    active: dict[str, Stage] = {}
    skipped = []
    for stage in stages:
        if stage.applies_to(scope):
            active[stage.id] = stage
        else:
            skipped.append(stage)

    sorter = TopologicalSorter({stage.id: stage.dependencies_for(active) for stage in active.values()})
    sorter.prepare()
    ready = set()
    groups = []
    while sorter.is_active():
        ready.update(sorter.get_ready())
        candidates = (stage for stage in active.values() if stage.id in ready)
        group = (next(candidates),) if mode == "opencode" else _parallel_group(candidates)
        groups.append(group)
        finished = tuple(stage.id for stage in group)
        sorter.done(*finished)
        ready.difference_update(finished)

    return Plan(tuple(groups), tuple(skipped), next(iter(declarations), None), scope)


def _parallel_group(candidates: Iterable[Stage]) -> tuple[Stage, ...]:
    group = []
    has_source_writer = False
    for stage in candidates:
        if stage.modifies_source:
            if has_source_writer:
                continue
            has_source_writer = True
        group.append(stage)
    return tuple(group)

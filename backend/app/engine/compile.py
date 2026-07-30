"""Compile a no-code block graph into an executable plan.

The builder hands over a flat list of block instances. This module resolves
each against the registry, fills in defaults, coerces and clamps parameters,
validates the combination, and emits a ``StrategyPlan`` that the engine can
run without ever looking at raw user input again.

Keeping compilation separate from execution is what lets the pre-backtest
explainer describe precisely what will run: it reads the same plan the engine
will execute, so the summary cannot drift from the behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.blocks.registry import BLOCKS_BY_ID, BlockDef


class CompileError(ValueError):
    """Raised when a graph cannot produce a runnable strategy."""


@dataclass
class BlockInstance:
    uid: str
    block_id: str
    definition: BlockDef
    params: dict[str, Any]
    weight: float = 1.0

    @property
    def stage(self) -> str:
        return self.definition.stage


@dataclass
class StrategyPlan:
    name: str
    universe: list[BlockInstance] = field(default_factory=list)
    signals: list[BlockInstance] = field(default_factory=list)
    combine: BlockInstance | None = None
    execution: BlockInstance | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def degrees_of_freedom(self) -> int:
        """Tunable knobs the user chose, used by the overfitting checks.

        Weighted combination adds one degree of freedom per signal, because
        each weight is independently tunable.
        """
        total = sum(b.definition.degrees_of_freedom for b in self.universe + self.signals)
        if self.combine and self.combine.params.get("mode") == "weighted":
            total += len(self.signals)
        return total

    @property
    def exit_rule(self) -> str:
        return (self.execution.params.get("exit_rule") if self.execution else None) or "horizon"

    def execution_param(self, key: str, fallback: Any = None) -> Any:
        if self.execution is None:
            return fallback
        return self.execution.params.get(key, fallback)


def _coerce(value: Any, param) -> Any:
    """Coerce and clamp one parameter to its declared type and bounds."""
    if param.type == "int":
        try:
            out = int(round(float(value)))
        except (TypeError, ValueError):
            out = int(param.default)
    elif param.type == "number":
        try:
            out = float(value)
        except (TypeError, ValueError):
            out = float(param.default)
    elif param.type == "boolean":
        out = bool(value)
    elif param.type == "multiselect":
        if not isinstance(value, (list, tuple, set)):
            out = list(param.default)
        else:
            out = [str(v) for v in value]
        allowed = {o["value"] for o in param.options}
        if allowed:
            out = [v for v in out if v in allowed]
        return out
    elif param.type == "select":
        allowed = {o["value"] for o in param.options}
        out = str(value)
        if allowed and out not in allowed:
            out = param.default
        return out
    else:
        return value

    if param.min is not None:
        out = max(out, type(out)(param.min))
    if param.max is not None:
        out = min(out, type(out)(param.max))
    return out


def compile_graph(graph: dict[str, Any]) -> StrategyPlan:
    raw_blocks = graph.get("blocks") or []
    if not isinstance(raw_blocks, list):
        raise CompileError("`blocks` must be a list")

    plan = StrategyPlan(name=str(graph.get("name") or "Untitled strategy"))
    seen_ids: set[str] = set()

    for index, raw in enumerate(raw_blocks):
        if not isinstance(raw, dict):
            raise CompileError(f"block #{index} is not an object")
        if raw.get("enabled") is False:
            continue

        block_id = str(raw.get("block_id") or "")
        definition = BLOCKS_BY_ID.get(block_id)
        if definition is None:
            raise CompileError(f"unknown block '{block_id}'")

        supplied = raw.get("params") or {}
        if not isinstance(supplied, dict):
            raise CompileError(f"params for '{block_id}' must be an object")

        params = {}
        for param in definition.params:
            params[param.key] = _coerce(supplied.get(param.key, param.default), param)

        instance = BlockInstance(
            uid=str(raw.get("uid") or f"{block_id}-{index}"),
            block_id=block_id,
            definition=definition,
            params=params,
            weight=float(raw.get("weight", 1.0) or 1.0),
        )

        if block_id in seen_ids and definition.stage in {"combine", "execution"}:
            raise CompileError(f"'{definition.label}' may only appear once")
        seen_ids.add(block_id)

        if definition.stage == "universe":
            plan.universe.append(instance)
        elif definition.stage == "signal":
            plan.signals.append(instance)
        elif definition.stage == "combine":
            plan.combine = instance
        elif definition.stage == "execution":
            plan.execution = instance

    _validate(plan, seen_ids)
    return plan


def _validate(plan: StrategyPlan, seen_ids: set[str]) -> None:
    if not plan.signals:
        raise CompileError(
            "A strategy needs at least one signal block — without one there is "
            "no rule for when to enter a position."
        )

    for signal in plan.signals:
        for requirement in signal.definition.requires:
            if requirement not in seen_ids:
                raise CompileError(
                    f"'{signal.definition.label}' requires the "
                    f"'{BLOCKS_BY_ID[requirement].label}' block"
                )

    # Defaults rather than hard errors: a graph missing these is still
    # runnable, and refusing to run would be unhelpful in a builder UI.
    if plan.combine is None:
        plan.combine = _default_instance("combine.logic")
        plan.warnings.append("No combination block set — defaulting to ALL must agree.")
    if plan.execution is None:
        plan.execution = _default_instance("execution.position")
        plan.warnings.append(
            "No execution block set — defaulting to a 4-observation horizon with $100 stakes."
        )

    # Contradictory bounds are silently unsatisfiable otherwise: the universe
    # would come back empty and look like missing data rather than a typo.
    for block in plan.universe:
        if block.block_id == "universe.price_band":
            if block.params["min_price"] >= block.params["max_price"]:
                raise CompileError(
                    "Price band is empty: the minimum price is at or above the maximum."
                )
        if block.block_id == "universe.time_to_resolution":
            if block.params["min_days"] >= block.params["max_days"]:
                raise CompileError(
                    "Time-to-resolution window is empty: the minimum is at or above the maximum."
                )

    if plan.combine.params.get("mode") == "all" and len(plan.signals) >= 4:
        plan.warnings.append(
            f"{len(plan.signals)} signals combined with ALL rarely fire together; "
            "expect a very small sample."
        )

    if plan.exit_rule == "resolution" and plan.execution_param("horizon") != 4:
        plan.warnings.append(
            "Horizon is ignored when holding to resolution."
        )


def _default_instance(block_id: str) -> BlockInstance:
    definition = BLOCKS_BY_ID[block_id]
    return BlockInstance(
        uid=f"{block_id}-default",
        block_id=block_id,
        definition=definition,
        params={p.key: p.default for p in definition.params},
    )

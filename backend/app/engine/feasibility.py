"""Pre-flight feasibility checks.

A signal can be perfectly well configured and still be unable to fire,
because the data underneath it does not carry what it needs. Left alone that
shows up as "0 trades" with no explanation, which is the least useful
possible answer for a non-coder.

These checks run against the *filtered* universe before the backtest and say
exactly which block cannot work and why. They are about data adequacy, which
is different from ``overfitting.py`` -- that judges a result, this judges
whether a result is obtainable at all.

Each check is derived from a real property of the shipped dataset:

- Polymarket's 15-minute snapshots carry no per-observation volume, so
  volume-spike has no series to compare against.
- No contract has both a multi-point price path and a recorded outcome, so
  path-based signals cannot be combined with a hold-to-resolution exit.
- The two venues' price data do not overlap in time, so cross-venue
  divergence has nothing to pair.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from app.engine.compile import StrategyPlan

# Minimum tradable observations per contract each signal needs to produce a
# value at all.
MIN_OBSERVATIONS = {
    "signal.momentum": lambda p: int(p["lookback"]) + 1,
    "signal.mean_reversion": lambda p: 2,
    "signal.volume_spike": lambda p: 3,
    "signal.favorite_longshot": lambda p: 1,
    "signal.cross_venue": lambda p: 1,
}

# Signals whose exit must be able to see a later quote.
PATH_SIGNALS = {"signal.momentum", "signal.mean_reversion", "signal.volume_spike"}


def _issue(level: str, code: str, title: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"level": level, "code": code, "title": title, "detail": detail, **extra}


def check(plan: StrategyPlan, candidates: pd.DataFrame) -> list[dict[str, Any]]:
    """Return blocking/advisory issues for this plan against this universe."""
    issues: list[dict[str, Any]] = []

    if candidates is None or candidates.empty:
        return [
            _issue(
                "error",
                "empty_universe",
                "No contracts match these filters",
                "Every contract was filtered out before any signal ran. Loosen the "
                "universe blocks — the volume floor and the time-to-resolution "
                "window are the usual culprits.",
            )
        ]

    resolution_mode = plan.exit_rule == "resolution"

    # The pool the exit rule actually permits.
    if resolution_mode:
        pool = candidates[candidates["resolution"].isin(["YES", "NO"])]
        if pool.empty:
            return [
                _issue(
                    "error",
                    "no_resolved_contracts",
                    "No contract in this universe has a recorded outcome",
                    "Hold-to-resolution needs contracts that both settled and have "
                    "a quote from while they were still trading. None of the "
                    "contracts passing these filters qualify. Switch the exit rule "
                    "to 'Fixed horizon', or widen the universe.",
                )
            ]
    else:
        pool = candidates

    obs_per_contract = pool.groupby("contract_id").size()
    max_obs = int(obs_per_contract.max()) if not obs_per_contract.empty else 0
    median_obs = float(obs_per_contract.median()) if not obs_per_contract.empty else 0.0

    # --- Path signals need a path ------------------------------------------
    for signal in plan.signals:
        needed_fn = MIN_OBSERVATIONS.get(signal.block_id)
        if needed_fn is None:
            continue
        needed = needed_fn(signal.params)
        if needed <= 1:
            continue

        eligible = int((obs_per_contract >= needed).sum())
        if eligible == 0:
            if resolution_mode and signal.block_id in PATH_SIGNALS:
                detail = (
                    f"'{signal.definition.label}' needs at least {needed} quotes from "
                    f"one contract to measure a move, but no contract with a "
                    f"recorded outcome has more than {max_obs}. In this dataset the "
                    f"settled contracts come from cross-sectional snapshots, which "
                    f"capture a single point each. Either switch the exit rule to "
                    f"'Fixed horizon', or use a price-level signal such as "
                    f"favourite–longshot, which needs only one quote."
                )
            else:
                detail = (
                    f"'{signal.definition.label}' needs at least {needed} quotes per "
                    f"contract, but the most any contract here has is {max_obs}. "
                    f"Reduce the lookback/window, or widen the universe to include "
                    f"contracts with denser price history."
                )
            issues.append(
                _issue(
                    "error",
                    "insufficient_path",
                    f"'{signal.definition.label}' cannot fire on this data",
                    detail,
                    block_id=signal.block_id,
                    required_observations=needed,
                    max_available=max_obs,
                )
            )
        elif eligible < 0.2 * len(obs_per_contract):
            issues.append(
                _issue(
                    "warning",
                    "sparse_path",
                    f"'{signal.definition.label}' will only fire on a fraction of the universe",
                    f"Only {eligible} of {len(obs_per_contract)} contracts have the "
                    f"{needed} quotes this signal needs (median is {median_obs:.0f}). "
                    f"The effective sample will be much smaller than the universe suggests.",
                    block_id=signal.block_id,
                    eligible_contracts=eligible,
                )
            )

    # --- Volume-spike needs per-observation volume -------------------------
    for signal in plan.signals:
        if signal.block_id != "signal.volume_spike":
            continue
        from app.engine.backtest import interval_volume

        # Judge the same derived series the signal will actually use, so the
        # check cannot disagree with the engine.
        volume = interval_volume(pool)
        varying = int(pool.assign(v=volume).groupby("contract_id")["v"].nunique().gt(1).sum())
        if pool["obs_volume"].notna().sum() == 0:
            issues.append(
                _issue(
                    "error",
                    "no_observation_volume",
                    "Volume spike has no per-quote volume to work with",
                    "The contracts in this universe record only a lifetime volume "
                    "total, not volume per quote, so there is no series to detect a "
                    "spike in. Polymarket's 15-minute snapshots are the main case. "
                    "Restrict the venue to Kalshi, whose tick history carries "
                    "per-quote volume, or drop this signal.",
                    block_id=signal.block_id,
                )
            )
        elif varying == 0:
            issues.append(
                _issue(
                    "error",
                    "constant_volume",
                    "Volume never changes within a contract here",
                    "Every quote for a given contract reports the same volume, so a "
                    "spike can never be detected. This happens when volume is a "
                    "contract-level total rather than a per-quote figure.",
                    block_id=signal.block_id,
                )
            )

    # --- Cross-venue needs two venues observed at the same time ------------
    for signal in plan.signals:
        if signal.block_id != "signal.cross_venue":
            continue
        venues = pool["venue"].unique().tolist()
        if len(venues) < 2:
            issues.append(
                _issue(
                    "error",
                    "single_venue",
                    "Cross-venue divergence needs both exchanges",
                    f"Only {venues[0] if venues else 'one venue'} survived the "
                    f"universe filters, so there is nothing to compare against. "
                    f"Enable both venues in the Venue block.",
                    block_id=signal.block_id,
                )
            )
            continue

        spans = pool.groupby("venue")["ts"].agg(["min", "max"])
        latest_start = spans["min"].max()
        earliest_end = spans["max"].min()
        if latest_start > earliest_end:
            ranges = ", ".join(
                f"{venue} {row['min'].date()}–{row['max'].date()}"
                for venue, row in spans.iterrows()
            )
            issues.append(
                _issue(
                    "error",
                    "no_venue_overlap",
                    "The two venues' price data do not overlap in time",
                    f"Comparing them would mean pricing a 2022 contract against a "
                    f"2026 one, which is meaningless. Observed ranges: {ranges}. "
                    f"This is a limitation of the shipped snapshots, not of the "
                    f"signal — connecting live credentials for both venues gives "
                    f"overlapping coverage.",
                    block_id=signal.block_id,
                    ranges=ranges,
                )
            )

    return issues


def blocking(issues: list[dict[str, Any]]) -> bool:
    return any(issue["level"] == "error" for issue in issues)

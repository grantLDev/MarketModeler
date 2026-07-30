"""Naive baselines.

A strategy's absolute return is close to meaningless on its own. What matters
is whether it beat what you would have got by doing something thoughtless on
the *same* contracts over the *same* period, paying the *same* costs.

All three baselines run over the identical candidate frame the strategy saw,
so any difference is attributable to signal selection rather than to a
friendlier universe.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.engine.compile import StrategyPlan


def _evaluate(frame: pd.DataFrame, direction: pd.Series, plan: StrategyPlan) -> dict[str, Any]:
    """Score a directional rule using the strategy's own exit and cost rules."""
    working = frame.copy()
    working["direction"] = direction
    working = working[working["direction"] != 0]
    if working.empty:
        return {"trade_count": 0}

    stake = float(plan.execution_param("stake", 100))
    fee = float(plan.execution_param("fee_per_contract", 0.01))
    max_per_contract = int(plan.execution_param("max_trades_per_contract", 1))

    working = working.sort_values(["contract_id", "ts"])
    working["entry_rank"] = working.groupby("contract_id").cumcount()
    working = working[working["entry_rank"] < max_per_contract]

    if plan.exit_rule == "resolution":
        working = working[working["resolution"].isin(["YES", "NO"])].copy()
        if working.empty:
            return {"trade_count": 0}
        working["exit_price"] = (working["resolution"] == "YES").astype(float)
    else:
        horizon = int(plan.execution_param("horizon", 4))
        source = frame.sort_values(["contract_id", "ts"])
        future = source.groupby("contract_id", sort=False)["yes_price"].shift(-horizon)
        working["exit_price"] = future.reindex(working.index)
        working = working[working["exit_price"].notna()]

    if working.empty:
        return {"trade_count": 0}

    price = working["yes_price"]
    exit_price = working["exit_price"]
    direction_values = working["direction"]

    cost = np.clip(np.where(direction_values > 0, price, 1.0 - price) + fee, 1e-6, None)
    payoff = np.where(direction_values > 0, exit_price, 1.0 - exit_price)
    returns = (payoff - cost) / cost

    return {
        "trade_count": int(len(working)),
        "win_rate": float((returns > 0).mean()),
        "avg_return_pct": float(np.mean(returns)),
        # Prediction-market returns are extremely right-skewed: a 2c longshot
        # that settles YES returns +4900%, so a couple of them can carry a
        # baseline's mean while its typical trade loses. The median is
        # reported alongside so that gap is visible rather than hidden.
        "median_return_pct": float(np.median(returns)),
        "total_pnl": float(np.sum(returns) * stake),
    }


def compare(frame: pd.DataFrame, trades: pd.DataFrame, plan: StrategyPlan) -> dict[str, Any]:
    strategy_return = float(trades["return_pct"].mean()) if not trades.empty else 0.0

    always_yes = _evaluate(frame, pd.Series(1, index=frame.index), plan)

    # "Back the favourite": buy whichever side the market already thinks is
    # more likely. This is the baseline most strategies fail to beat.
    favourite = pd.Series(
        np.where(frame["yes_price"] >= 0.5, 1, -1), index=frame.index
    )
    favourite_result = _evaluate(frame, favourite, plan)

    # Seeded so the comparison is reproducible across runs of the same data.
    rng = np.random.default_rng(20240517)
    coin = pd.Series(rng.choice([-1, 1], size=len(frame)), index=frame.index)
    random_result = _evaluate(frame, coin, plan)

    results = {
        "always_yes": {"label": "Always buy YES", **always_yes},
        "always_favorite": {"label": "Always back the favourite", **favourite_result},
        "random": {"label": "Random coin flip", **random_result},
    }

    for entry in results.values():
        baseline_return = entry.get("avg_return_pct")
        entry["strategy_edge"] = (
            float(strategy_return - baseline_return) if baseline_return is not None else None
        )
        entry["beaten"] = bool(
            baseline_return is not None and strategy_return > baseline_return
        )

    results["strategy_avg_return_pct"] = strategy_return
    results["strategy_median_return_pct"] = (
        float(trades["return_pct"].median()) if not trades.empty else 0.0
    )
    # Flag when a baseline's mean is being carried by a handful of outliers,
    # so "you lost to always-buy-YES" can be read with the right scepticism.
    for entry in results.values():
        if not isinstance(entry, dict) or "median_return_pct" not in entry:
            continue
        mean_return = entry.get("avg_return_pct")
        median_return = entry.get("median_return_pct")
        entry["outlier_driven"] = bool(
            mean_return is not None
            and median_return is not None
            and median_return <= 0 < mean_return
        )
    results["beat_all"] = all(
        entry["beaten"]
        for key, entry in results.items()
        if isinstance(entry, dict) and "beaten" in entry
    )
    return results

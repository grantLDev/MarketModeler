"""Overfitting safeguards.

Every check returns a structured warning rather than a bare string, so the UI
can rank them and explain *why* each one fired.

The thresholds below are heuristics, not theorems. They are stated as
constants with their reasoning attached so a user can see what standard they
are being held to and disagree with it, which is more honest than burying the
numbers in conditionals.

The checks:

1. ``sample_size``          -- is there enough data to conclude anything?
2. ``over_parameterization``-- knobs relative to trades
3. ``category_concentration``/``period_concentration``/``contract_concentration``
                            -- is the edge one lucky pocket?
4. ``oos_degradation``      -- does it survive the hold-out?
5. ``fold_consistency``     -- did it work repeatedly, or once?
6. ``baseline``             -- does it beat doing something thoughtless?
7. ``repeat_entries``       -- is the sample size real or double-counted?
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.engine.compile import StrategyPlan

# Trades needed per tunable parameter before a result means much. The
# convention in applied statistics is 10-20 observations per free parameter;
# prediction-market returns are noisier than most, so this is set higher.
TRADES_PER_PARAMETER = 25

# Below this, sampling error dominates any plausible edge.
MIN_TRADES_MEANINGFUL = 30
MIN_TRADES_RELIABLE = 100

# A single category/period/contract contributing more than this share of gross
# P&L means the headline number describes that pocket, not the strategy.
CONCENTRATION_WARN = 0.60
CONCENTRATION_SEVERE = 0.80

# Out-of-sample average return falling this far below in-sample.
DEGRADATION_WARN = 0.50

# Fraction of walk-forward folds that must be profitable.
CONSISTENCY_WARN = 0.60


def _warning(level: str, code: str, title: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"level": level, "code": code, "title": title, "detail": detail, **extra}


def _concentration(
    breakdown: list[dict[str, Any]], key: str, label: str, code: str
) -> dict[str, Any] | None:
    """Flag when one bucket dominates gross P&L."""
    if not breakdown or len(breakdown) < 2:
        return None
    profitable = [row for row in breakdown if row["total_pnl"] > 0]
    if not profitable:
        return None
    total = sum(row["total_pnl"] for row in profitable)
    if total <= 0:
        return None
    top = max(profitable, key=lambda r: r["total_pnl"])
    share = top["total_pnl"] / total
    if share < CONCENTRATION_WARN:
        return None
    level = "error" if share >= CONCENTRATION_SEVERE else "warning"
    return _warning(
        level,
        code,
        f"Profit concentrated in one {label}",
        f"{share:.0%} of gross profit comes from {label} '{top[key]}' "
        f"({top['trades']} of the trades). The headline result describes that "
        f"pocket more than it describes the strategy. Either restrict the model "
        f"to it deliberately and re-test, or confirm the edge survives without it.",
        share=float(share),
        bucket=str(top[key]),
        trades=int(top["trades"]),
    )


def evaluate(
    plan: StrategyPlan,
    trades: pd.DataFrame,
    summary: dict[str, Any],
    frame: pd.DataFrame,
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    trade_count = int(len(trades))
    dof = plan.degrees_of_freedom

    # --- 1. Absolute sample size -------------------------------------------
    if trade_count < MIN_TRADES_MEANINGFUL:
        warnings.append(
            _warning(
                "error",
                "sample_size",
                "Sample far too small to trust",
                f"{trade_count} trades. Below roughly {MIN_TRADES_MEANINGFUL}, "
                f"the confidence interval on the win rate is wider than any edge "
                f"you are trying to measure — a run like this can look excellent "
                f"purely by chance. Widen the universe or loosen the filters.",
                trade_count=trade_count,
            )
        )
    elif trade_count < MIN_TRADES_RELIABLE:
        # Standard error on a proportion, the honest way to express this.
        win_rate = summary.get("win_rate") or 0.5
        stderr = float(np.sqrt(max(win_rate * (1 - win_rate), 1e-9) / trade_count))
        warnings.append(
            _warning(
                "warning",
                "sample_size",
                "Small sample — treat the numbers as indicative",
                f"{trade_count} trades gives a standard error of about "
                f"{stderr:.1%} on the win rate, so the true value plausibly sits "
                f"anywhere in {max(0.0, win_rate - 2 * stderr):.0%}–"
                f"{min(1.0, win_rate + 2 * stderr):.0%}.",
                trade_count=trade_count,
                standard_error=stderr,
            )
        )

    # --- 2. Over-parameterization ------------------------------------------
    if dof > 0:
        required = dof * TRADES_PER_PARAMETER
        if trade_count < required:
            warnings.append(
                _warning(
                    "error" if trade_count < required / 2 else "warning",
                    "over_parameterization",
                    "More tunable parameters than the data can support",
                    f"The model exposes {dof} tunable parameters but produced only "
                    f"{trade_count} trades — roughly {trade_count / dof:.0f} per "
                    f"parameter, against a working minimum of {TRADES_PER_PARAMETER}. "
                    f"With this many knobs it is usually possible to fit noise. "
                    f"Remove filters you cannot justify from first principles, or "
                    f"widen the universe to about {required} trades.",
                    degrees_of_freedom=dof,
                    trades_per_parameter=float(trade_count / dof),
                    recommended_trades=required,
                )
            )

    if trade_count == 0:
        return warnings

    # --- 3. Concentration ---------------------------------------------------
    for breakdown_key, key, label, code in (
        ("by_category", "category", "category", "category_concentration"),
        ("by_period", "period", "time period", "period_concentration"),
        ("by_venue", "venue", "venue", "venue_concentration"),
    ):
        found = _concentration(summary.get(breakdown_key, []), key, label, code)
        if found:
            warnings.append(found)

    # A handful of contracts carrying the result is the most direct form of
    # this problem, and the breakdowns above can hide it.
    if trade_count >= 10:
        by_contract = trades.groupby("contract_id")["pnl"].sum()
        gains = by_contract[by_contract > 0]
        if len(gains) > 1 and gains.sum() > 0:
            top_share = float(gains.nlargest(max(1, len(gains) // 20)).sum() / gains.sum())
            if top_share >= CONCENTRATION_SEVERE:
                warnings.append(
                    _warning(
                        "warning",
                        "contract_concentration",
                        "A few contracts carry the entire result",
                        f"The top 5% of winning contracts account for {top_share:.0%} "
                        f"of gross profit. The strategy is closer to a handful of "
                        f"lucky positions than a repeatable process.",
                        share=top_share,
                    )
                )

    # --- 4. Out-of-sample degradation --------------------------------------
    split = summary.get("sample_split", {})
    if split.get("available"):
        in_sample = split["in_sample"]
        out_sample = split["out_of_sample"]
        is_return = in_sample.get("avg_return_pct")
        oos_return = out_sample.get("avg_return_pct")
        if is_return and is_return > 0:
            if oos_return is not None and oos_return <= 0:
                warnings.append(
                    _warning(
                        "error",
                        "oos_degradation",
                        "Edge disappears out of sample",
                        f"In-sample average return is {is_return:+.2%} but "
                        f"out-of-sample is {oos_return:+.2%}. The pattern did not "
                        f"survive into unseen data, which is the signature of a "
                        f"model fitted to its own history.",
                        in_sample=is_return,
                        out_of_sample=oos_return,
                    )
                )
            elif oos_return is not None and (1 - oos_return / is_return) >= DEGRADATION_WARN:
                warnings.append(
                    _warning(
                        "warning",
                        "oos_degradation",
                        "Performance drops sharply out of sample",
                        f"Average return falls from {is_return:+.2%} in-sample to "
                        f"{oos_return:+.2%} out-of-sample, a "
                        f"{(1 - oos_return / is_return):.0%} decline. Expect live "
                        f"results nearer the out-of-sample figure.",
                        in_sample=is_return,
                        out_of_sample=oos_return,
                    )
                )
    elif split.get("reason"):
        warnings.append(
            _warning(
                "info",
                "oos_unavailable",
                "No out-of-sample test was possible",
                f"Could not hold out a test period: {split['reason']}. Results are "
                f"in-sample only and should be read as a hypothesis, not evidence.",
            )
        )

    # --- 5. Walk-forward consistency ---------------------------------------
    validation = summary.get("walk_forward", {})
    if validation.get("available"):
        consistency = validation.get("consistency", 0.0)
        if consistency < CONSISTENCY_WARN:
            warnings.append(
                _warning(
                    "warning",
                    "fold_consistency",
                    "Edge is not consistent across time",
                    f"Only {validation['profitable_folds']} of "
                    f"{validation['total_folds']} walk-forward periods were "
                    f"profitable. A durable edge shows up in most periods; this "
                    f"looks more like one good stretch carrying the average.",
                    consistency=float(consistency),
                )
            )
    elif validation.get("reason"):
        warnings.append(
            _warning(
                "info",
                "walk_forward_unavailable",
                "Walk-forward validation was skipped",
                validation["reason"],
            )
        )

    # --- 6. Baselines -------------------------------------------------------
    baselines = summary.get("baselines", {})
    for code in ("always_favorite", "always_yes", "random"):
        entry = baselines.get(code)
        if isinstance(entry, dict) and entry.get("trade_count") and not entry.get("beaten"):
            level = "error" if code == "random" else "warning"
            detail = (
                f"The strategy averages "
                f"{baselines.get('strategy_avg_return_pct', 0):+.2%} per trade "
                f"against {entry['avg_return_pct']:+.2%} for {entry['label'].lower()}. "
                f"The blocks are not adding value over that baseline."
            )
            if entry.get("outlier_driven"):
                # Downgrade: losing to a mean carried by two lottery tickets is
                # a fact about the sample, not evidence the strategy is bad.
                level = "warning"
                detail = (
                    f"The strategy averages "
                    f"{baselines.get('strategy_avg_return_pct', 0):+.2%} per trade "
                    f"against {entry['avg_return_pct']:+.2%} for "
                    f"{entry['label'].lower()} — but that baseline's *median* "
                    f"trade returns {entry['median_return_pct']:+.2%}, so its "
                    f"average is being carried by a few longshots that happened "
                    f"to settle YES. Read this as a warning about how thin and "
                    f"skewed this sample is, not as proof the baseline is better."
                )
            warnings.append(
                _warning(
                    level,
                    f"baseline_{code}",
                    f"Does not beat '{entry['label'].lower()}'",
                    detail,
                    baseline_return=entry["avg_return_pct"],
                    outlier_driven=bool(entry.get("outlier_driven")),
                )
            )

    # --- 7. Correlated repeat entries --------------------------------------
    unique_contracts = int(trades["contract_id"].nunique())
    if unique_contracts and trade_count / unique_contracts > 3:
        warnings.append(
            _warning(
                "warning",
                "repeat_entries",
                "Sample size is inflated by repeat entries",
                f"{trade_count} trades span only {unique_contracts} contracts "
                f"({trade_count / unique_contracts:.1f} per contract). Repeated "
                f"entries on one contract are highly correlated, so the effective "
                f"sample is closer to {unique_contracts}. Set 'Max entries per "
                f"contract' to 1 for an honest count.",
                unique_contracts=unique_contracts,
            )
        )

    order = {"error": 0, "warning": 1, "info": 2}
    return sorted(warnings, key=lambda w: order.get(w["level"], 3))


def health_score(warnings: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll the warnings into one number for the report header."""
    errors = sum(1 for w in warnings if w["level"] == "error")
    warns = sum(1 for w in warnings if w["level"] == "warning")
    score = max(0, 100 - errors * 30 - warns * 12)
    if errors:
        verdict = "Not trustworthy yet"
    elif warns >= 3:
        verdict = "Fragile"
    elif warns:
        verdict = "Plausible, with caveats"
    else:
        verdict = "Holds up"
    return {"score": score, "verdict": verdict, "errors": errors, "warnings": warns}

"""Plain-language strategy explanation and post-run tuning suggestions.

Two jobs:

``describe_plan``  runs before a backtest and restates the assembled model the
way an analyst would say it back to you — what it filters for, what it is
trying to capture, and what has to be true for it to make money.

``suggest``  runs after and produces tuning advice derived from that run's own
breakdowns. Every suggestion cites the numbers that motivated it; there is no
static advice list.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from app.engine.compile import StrategyPlan

# What each signal is fundamentally betting on. Used to build the "thesis"
# sentence and to detect strategies that contradict themselves.
SIGNAL_THESIS = {
    "signal.momentum": (
        "information arrives gradually, so a probability that has started moving "
        "keeps moving"
    ),
    "signal.mean_reversion": (
        "the market overreacts to news, so sharp moves partly retrace"
    ),
    "signal.volume_spike": (
        "a surge in trading marks genuinely new information rather than noise"
    ),
    "signal.favorite_longshot": (
        "bettors systematically overpay for longshots and underpay for near-certainties"
    ),
    "signal.cross_venue": (
        "the same event should carry the same probability on both exchanges, and "
        "gaps close"
    ),
}

CONTRADICTIONS = [
    (
        {"signal.momentum", "signal.mean_reversion"},
        "Momentum and mean reversion make opposite bets on the same price move. "
        "Combined with ALL they will rarely both fire; combined with ANY they "
        "will often cancel out. Consider keeping one, or separating them by "
        "time-to-resolution band.",
    ),
]


def _format_list(items: list[str]) -> str:
    items = [str(i) for i in items if str(i)]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def describe_plan(plan: StrategyPlan, universe_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """Restate the assembled model in plain language, before it runs."""
    # --- What it trades ----------------------------------------------------
    filters: list[str] = []
    venues = ["Kalshi", "Polymarket"]

    for block in plan.universe:
        params = block.params
        if block.block_id == "universe.venue":
            selected = params.get("venues") or []
            venues = [v.title() if v != "polymarket" else "Polymarket" for v in selected]
            venues = ["Kalshi" if v.lower() == "kalshi" else "Polymarket" for v in selected]
            filters.append(f"listed on {_format_list(venues)}")
        elif block.block_id == "universe.category":
            categories = params.get("categories") or []
            if categories:
                filters.append(f"in {_format_list(categories)}")
            else:
                filters.append("across every category")
        elif block.block_id == "universe.time_to_resolution":
            filters.append(
                f"settling between {params['min_days']:g} and {params['max_days']:g} "
                f"days after entry"
            )
        elif block.block_id == "universe.liquidity":
            parts = []
            if params["min_volume"]:
                parts.append(f"at least {params['min_volume']:,.0f} contracts of volume")
            if params["min_liquidity"]:
                parts.append(f"{params['min_liquidity']:,.0f} of resting liquidity")
            if parts:
                filters.append("with " + _format_list(parts))
        elif block.block_id == "universe.price_band":
            filters.append(
                f"priced between {params['min_price']:.0%} and {params['max_price']:.0%}"
            )

    universe_sentence = (
        f"This model looks at contracts {_format_list(filters)}."
        if filters
        else "This model considers every contract in the database, unfiltered."
    )

    # --- What it looks for -------------------------------------------------
    signal_sentences = []
    for signal in plan.signals:
        template = signal.definition.plain_language
        try:
            rendered = template.format(**signal.params)
        except (KeyError, IndexError, ValueError):
            rendered = signal.definition.summary
        signal_sentences.append(rendered)

    mode = plan.combine.params.get("mode", "all") if plan.combine else "all"
    if len(signal_sentences) == 1:
        signal_sentence = f"It enters by {signal_sentences[0]}."
    elif mode == "all":
        signal_sentence = (
            "It only enters when every one of these agrees: "
            + _format_list(signal_sentences)
            + "."
        )
    elif mode == "any":
        signal_sentence = (
            "It enters as soon as any of these fires: "
            + _format_list(signal_sentences)
            + "."
        )
    else:
        threshold = plan.combine.params.get("threshold", 0.5)
        signal_sentence = (
            f"It blends these into a weighted score and enters when the blend "
            f"clears {threshold:.2f}: " + _format_list(signal_sentences) + "."
        )

    # --- How it exits ------------------------------------------------------
    stake = plan.execution_param("stake", 100)
    fee = plan.execution_param("fee_per_contract", 0.01)
    if plan.exit_rule == "resolution":
        exit_sentence = (
            f"Positions are held to settlement, so each one pays out at 0 or 1. "
            f"Every trade stakes ${stake:,.0f}, and {fee:.0%} is charged against "
            f"the entry price as a round-trip cost."
        )
    else:
        horizon = plan.execution_param("horizon", 4)
        exit_sentence = (
            f"Positions are closed {horizon} observations after entry at whatever "
            f"the market is quoting then — this is a price-movement strategy, not "
            f"a bet on the final outcome. Every trade stakes ${stake:,.0f}, with "
            f"{fee:.0%} charged as a round-trip cost."
        )

    # --- The thesis --------------------------------------------------------
    theses = [SIGNAL_THESIS[s.block_id] for s in plan.signals if s.block_id in SIGNAL_THESIS]
    if theses:
        thesis = (
            "For this to make money, it has to be true that "
            + _format_list(theses)
            + "."
        )
    else:
        thesis = "This model has no stated market thesis."

    # --- Cautions ----------------------------------------------------------
    cautions: list[str] = list(plan.warnings)
    signal_ids = {s.block_id for s in plan.signals}
    for combination, message in CONTRADICTIONS:
        if combination.issubset(signal_ids):
            cautions.append(message)

    if plan.exit_rule == "resolution":
        cautions.append(
            "Holding to resolution restricts the test to contracts whose outcome "
            "is recorded *and* which have a quote from while they were still "
            "trading. That is a much smaller sample than the horizon exit uses."
        )

    if not any(b.block_id == "universe.liquidity" for b in plan.universe):
        cautions.append(
            "No volume floor is set. Illiquid contracts have stale prices that "
            "look mispriced but cannot actually be traded, which tends to "
            "flatter a backtest."
        )

    if plan.degrees_of_freedom > 6:
        cautions.append(
            f"This model exposes {plan.degrees_of_freedom} tunable parameters. "
            f"Each one is another chance to fit noise — you will want roughly "
            f"{plan.degrees_of_freedom * 25} trades to justify them."
        )

    goal = (
        "capture short-term price movement"
        if plan.exit_rule == "horizon"
        else "buy contracts that settle in your favour"
    )

    return {
        "name": plan.name,
        "headline": f"A model that aims to {goal} on {_format_list(venues)}.",
        "universe": universe_sentence,
        "signals": signal_sentence,
        "execution": exit_sentence,
        "thesis": thesis,
        "cautions": cautions,
        "degrees_of_freedom": plan.degrees_of_freedom,
        "signal_count": len(plan.signals),
        "filter_count": len(plan.universe),
        "universe_stats": universe_stats or {},
    }


# --------------------------------------------------------------------------
# Post-run suggestions
# --------------------------------------------------------------------------


def _best_and_worst(breakdown: list[dict[str, Any]], key: str, min_trades: int = 8):
    eligible = [row for row in breakdown if row["trades"] >= min_trades]
    if len(eligible) < 2:
        return None, None
    ordered = sorted(eligible, key=lambda r: r["avg_return_pct"], reverse=True)
    return ordered[0], ordered[-1]


def suggest(
    plan: StrategyPlan, trades: pd.DataFrame, summary: dict[str, Any]
) -> list[dict[str, Any]]:
    """Concrete, numbers-first tuning suggestions from this run's breakdowns."""
    out: list[dict[str, Any]] = []
    if trades.empty:
        return out

    # --- Time-to-resolution band -------------------------------------------
    best, worst = _best_and_worst(summary.get("by_time_to_resolution", []), "bucket")
    if best and worst and best["avg_return_pct"] > 0 >= worst["avg_return_pct"]:
        out.append(
            {
                "priority": "high",
                "title": f"Your edge sits in the {best['bucket']} band",
                "detail": (
                    f"Contracts {best['bucket']} from resolution returned "
                    f"{best['avg_return_pct']:+.2%} per trade across {best['trades']} "
                    f"trades, while the {worst['bucket']} band returned "
                    f"{worst['avg_return_pct']:+.2%} over {worst['trades']}. "
                    f"Narrowing the time-to-resolution filter to the {best['bucket']} "
                    f"band would drop the losing cohort — but re-run afterwards, "
                    f"because a narrower filter also shrinks your sample."
                ),
                "action": "tighten_time_to_resolution",
                "evidence": {"best": best, "worst": worst},
            }
        )

    # --- Category ----------------------------------------------------------
    best, worst = _best_and_worst(summary.get("by_category", []), "category")
    if best and worst and best["avg_return_pct"] > worst["avg_return_pct"]:
        if worst["avg_return_pct"] < 0 < best["avg_return_pct"]:
            out.append(
                {
                    "priority": "high",
                    "title": f"'{worst['category']}' is dragging the model down",
                    "detail": (
                        f"'{best['category']}' returned {best['avg_return_pct']:+.2%} "
                        f"per trade over {best['trades']} trades; "
                        f"'{worst['category']}' lost {worst['avg_return_pct']:+.2%} "
                        f"over {worst['trades']}. Excluding the losing category is "
                        f"the obvious move, but only do it if you can say why the "
                        f"signal should not work there — otherwise you are fitting "
                        f"to noise."
                    ),
                    "action": "filter_category",
                    "evidence": {"best": best, "worst": worst},
                }
            )

    # --- Entry price band --------------------------------------------------
    best, worst = _best_and_worst(summary.get("by_entry_price", []), "bucket")
    if best and worst and best["avg_return_pct"] > 0 >= worst["avg_return_pct"]:
        out.append(
            {
                "priority": "medium",
                "title": f"Entries around {best['bucket']} perform best",
                "detail": (
                    f"Trades entered at {best['bucket']} returned "
                    f"{best['avg_return_pct']:+.2%} versus "
                    f"{worst['avg_return_pct']:+.2%} at {worst['bucket']}. "
                    f"Tightening the price band towards {best['bucket']} is worth "
                    f"testing — note that price band and time-to-resolution are "
                    f"correlated, so change one at a time."
                ),
                "action": "tighten_price_band",
                "evidence": {"best": best, "worst": worst},
            }
        )

    # --- Side bias ---------------------------------------------------------
    by_side = {row["side"]: row for row in summary.get("by_side", [])}
    if len(by_side) == 2:
        yes_side, no_side = by_side.get("YES"), by_side.get("NO")
        if yes_side and no_side and min(yes_side["trades"], no_side["trades"]) >= 8:
            gap = yes_side["avg_return_pct"] - no_side["avg_return_pct"]
            if abs(gap) > 0.05:
                stronger = "YES" if gap > 0 else "NO"
                weaker = "NO" if gap > 0 else "YES"
                out.append(
                    {
                        "priority": "medium",
                        "title": f"Only the {stronger} side is working",
                        "detail": (
                            f"{stronger} entries returned "
                            f"{by_side[stronger]['avg_return_pct']:+.2%} across "
                            f"{by_side[stronger]['trades']} trades, against "
                            f"{by_side[weaker]['avg_return_pct']:+.2%} on "
                            f"{by_side[weaker]['trades']} {weaker} trades. A "
                            f"one-sided edge often points at a structural bias "
                            f"(longshots being overpriced, for instance) rather "
                            f"than at your signal."
                        ),
                        "action": "investigate_side_bias",
                        "evidence": {"yes": yes_side, "no": no_side},
                    }
                )

    # --- Costs -------------------------------------------------------------
    fee = float(plan.execution_param("fee_per_contract", 0.01))
    avg_return = summary.get("avg_return_pct") or 0.0
    if avg_return > 0 and fee > 0:
        entry_cost = float(trades["entry_cost"].mean())
        fee_drag = fee / entry_cost if entry_cost else 0
        if fee_drag > avg_return * 0.5:
            out.append(
                {
                    "priority": "high",
                    "title": "Trading costs eat most of the edge",
                    "detail": (
                        f"At {fee:.1%} per round trip, costs are worth about "
                        f"{fee_drag:.2%} per trade against a gross return of "
                        f"{avg_return:+.2%}. This edge is only real if you can "
                        f"actually trade at or inside that cost — check it against "
                        f"the real fee schedule before believing the result."
                    ),
                    "action": "review_costs",
                    "evidence": {"fee": fee, "fee_drag": fee_drag},
                }
            )

    # --- Sample size -------------------------------------------------------
    if len(trades) < 100:
        loosest = None
        for block in plan.universe:
            if block.block_id == "universe.time_to_resolution":
                loosest = "time-to-resolution window"
            elif block.block_id == "universe.liquidity" and loosest is None:
                loosest = "volume floor"
        out.append(
            {
                "priority": "high" if len(trades) < 30 else "medium",
                "title": "Grow the sample before trusting any of this",
                "detail": (
                    f"{len(trades)} trades is not enough to separate skill from "
                    f"luck. Widening the "
                    f"{loosest or 'universe filters'} or allowing both venues "
                    f"would raise the count. Do this before tuning anything else — "
                    f"tuning on a small sample is how models get overfitted."
                ),
                "action": "widen_universe",
                "evidence": {"trade_count": len(trades)},
            }
        )

    # --- Walk-forward ------------------------------------------------------
    validation = summary.get("walk_forward", {})
    if validation.get("available") and validation.get("consistency", 1) < 0.6:
        losing = [f["fold"] for f in validation["folds"] if not f["profitable"]]
        out.append(
            {
                "priority": "high",
                "title": "The edge does not hold across periods",
                "detail": (
                    f"Periods {', '.join(map(str, losing))} of "
                    f"{validation['total_folds']} lost money. Look at what those "
                    f"periods have in common — often a single category or a news "
                    f"event dominates them — rather than tuning parameters until "
                    f"the average looks better."
                ),
                "action": "investigate_periods",
                "evidence": validation,
            }
        )

    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda s: order.get(s["priority"], 3))

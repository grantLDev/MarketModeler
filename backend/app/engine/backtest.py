"""The backtest engine.

Execution order:

1. Build the candidate table -- every (contract, observation) pair that could
   in principle be an entry.
2. Apply universe filters.
3. Compute features using only data at or before each decision point.
4. Score signals, combine them, and select entries.
5. Attach exits and compute per-trade P&L.
6. Split in-sample/out-of-sample, run walk-forward folds, compare against
   baselines, and run the overfitting checks.

Two rules are enforced structurally rather than by convention:

**No entry on a settled quote.** Only observations with
``is_pre_resolution`` may open a position. Without this the engine would
"discover" that settled contracts trade at their own outcome and report a
perfect strategy. See ``app/ingest/normalize.py``.

**No feature may read forward.** Every feature is a backward-looking
``groupby.shift``/``rolling`` over a time-sorted frame. Only the *exit* looks
forward, which is the outcome being measured, not an input to the decision.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from app.db import load_frames
from app.engine import baselines as baseline_mod
from app.engine import feasibility
from app.engine import metrics as metrics_mod
from app.engine import overfitting
from app.engine.compile import StrategyPlan

log = logging.getLogger(__name__)

ProgressFn = Callable[[dict[str, Any]], None]

# Minimum observations a contract needs before any rolling feature is usable.
MIN_OBS_FOR_FEATURES = 2


@dataclass
class BacktestResult:
    plan_name: str
    trades: pd.DataFrame
    summary: dict[str, Any]
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, max_trades: int = 400) -> dict[str, Any]:
        ledger = self.trades
        if len(ledger) > max_trades:
            ledger = ledger.sort_values("pnl", key=abs, ascending=False).head(max_trades)
        return {
            "plan_name": self.plan_name,
            "summary": self.summary,
            "diagnostics": self.diagnostics,
            "trades": _jsonify(ledger),
            "trades_truncated": bool(len(self.trades) > max_trades),
            "trade_count": int(len(self.trades)),
        }


def _jsonify(frame: pd.DataFrame) -> list[dict[str, Any]]:
    if frame.empty:
        return []
    out = frame.copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = out.replace({np.nan: None})
    return out.to_dict("records")


# --------------------------------------------------------------------------
# Candidate construction
# --------------------------------------------------------------------------


def _apply_universe(candidates: pd.DataFrame, plan: StrategyPlan) -> tuple[pd.DataFrame, list[dict]]:
    """Apply universe blocks in order, recording the funnel as we go."""
    funnel: list[dict] = [
        {
            "stage": "tradable observations",
            "detail": "quotes captured while the contract was still live",
            "contracts": int(candidates["contract_id"].nunique()),
            "rows": int(len(candidates)),
        }
    ]

    for block in plan.universe:
        # Track contracts, not rows: the funnel is displayed in contracts, and
        # mixing the two units makes a filter look like it removed far more
        # than it did.
        before_contracts = int(candidates["contract_id"].nunique())
        before_rows = len(candidates)
        params = block.params

        if block.block_id == "universe.venue":
            venues = params.get("venues") or []
            if venues:
                candidates = candidates[candidates["venue"].isin(venues)]

        elif block.block_id == "universe.category":
            categories = params.get("categories") or []
            if categories:
                lowered = {c.lower() for c in categories}
                candidates = candidates[candidates["category"].str.lower().isin(lowered)]

        elif block.block_id == "universe.time_to_resolution":
            days = candidates["days_to_resolution"]
            candidates = candidates[
                days.notna()
                & (days >= float(params["min_days"]))
                & (days <= float(params["max_days"]))
            ]

        elif block.block_id == "universe.liquidity":
            min_volume = float(params["min_volume"])
            min_liquidity = float(params["min_liquidity"])
            if min_volume > 0:
                # Fall back to the contract-level total when an observation
                # carries no volume of its own (snapshot rows often do not).
                volume = candidates["obs_volume"].fillna(candidates["contract_volume"])
                candidates = candidates[volume.fillna(0) >= min_volume]
            if min_liquidity > 0:
                liquidity = candidates["obs_liquidity"].fillna(candidates["contract_liquidity"])
                candidates = candidates[liquidity.fillna(0) >= min_liquidity]

        elif block.block_id == "universe.price_band":
            price = candidates["yes_price"]
            candidates = candidates[
                (price >= float(params["min_price"])) & (price <= float(params["max_price"]))
            ]

        after_contracts = int(candidates["contract_id"].nunique())
        funnel.append(
            {
                "stage": block.definition.label,
                "detail": block.definition.summary,
                "contracts": after_contracts,
                "rows": int(len(candidates)),
                "removed": before_contracts - after_contracts,
                "removed_rows": int(before_rows - len(candidates)),
            }
        )

    return candidates, funnel


def build_candidates(plan: StrategyPlan, frames: dict[str, pd.DataFrame] | None = None):
    frames = frames or load_frames()
    observations = frames["observations"]
    contracts = frames["contracts"]

    if observations.empty:
        return observations, []

    # RULE 1: settled quotes can never be entries.
    candidates = observations[observations["is_pre_resolution"]].copy()

    contract_cols = contracts[
        ["id", "title", "volume", "liquidity", "duration_days", "status"]
    ].rename(
        columns={
            "id": "contract_id",
            "volume": "contract_volume",
            "liquidity": "contract_liquidity",
        }
    )
    candidates = candidates.merge(contract_cols, on="contract_id", how="left")
    candidates = candidates.rename(
        columns={"volume": "obs_volume", "liquidity": "obs_liquidity"}
    )

    candidates["days_to_resolution"] = (
        candidates["close_at"] - candidates["ts"]
    ).dt.total_seconds() / 86400.0

    candidates = candidates.sort_values(["contract_id", "ts"]).reset_index(drop=True)
    return _apply_universe(candidates, plan)


# --------------------------------------------------------------------------
# Features and signals
# --------------------------------------------------------------------------


def interval_volume(frame: pd.DataFrame) -> pd.Series:
    """Per-interval traded volume, whatever form the source reports.

    Venues differ here and it matters: Kalshi's tick history reports a
    *cumulative* volume that only ever rises, so comparing it to its own
    rolling mean would never show a spike. When a contract's volume series is
    non-decreasing it is treated as cumulative and differenced; otherwise it
    is already per-interval and used as-is.
    """
    volume = frame["obs_volume"].fillna(frame["contract_volume"])
    working = frame[["contract_id"]].copy()
    working["v"] = volume

    diffs = working.groupby("contract_id", sort=False)["v"].diff()
    # A series with no meaningful decreases is cumulative.
    negatives = int((diffs < -1e-9).sum())
    if negatives == 0 and diffs.notna().any():
        return diffs.fillna(0.0).clip(lower=0.0)
    return volume


def compute_features(candidates: pd.DataFrame, plan: StrategyPlan) -> pd.DataFrame:
    """Backward-looking features only.

    Every column here is derived from a shift or a trailing rolling window
    within a contract, so no value can encode information from after its own
    timestamp.
    """
    frame = candidates.sort_values(["contract_id", "ts"]).copy()
    grouped = frame.groupby("contract_id", sort=False)["yes_price"]
    frame["obs_index"] = frame.groupby("contract_id", sort=False).cumcount()
    frame["obs_count"] = frame.groupby("contract_id", sort=False)["yes_price"].transform("size")

    for signal in plan.signals:
        params = signal.params

        if signal.block_id == "signal.momentum":
            lookback = int(params["lookback"])
            frame[f"mom_{signal.uid}"] = frame["yes_price"] - grouped.shift(lookback)

        elif signal.block_id == "signal.mean_reversion":
            window = int(params["window"])
            rolled = grouped.rolling(window, min_periods=2).mean()
            frame[f"mean_{signal.uid}"] = rolled.reset_index(level=0, drop=True)

        elif signal.block_id == "signal.volume_spike":
            window = int(params["window"])
            frame["_vol"] = interval_volume(frame)
            baseline = (
                frame.groupby("contract_id", sort=False)["_vol"]
                .rolling(window, min_periods=2)
                .mean()
                .reset_index(level=0, drop=True)
            )
            # Both series are shifted by one so the bar being judged is not
            # part of the baseline it is judged against.
            frame[f"volbase_{signal.uid}"] = frame.groupby("contract_id", sort=False)[
                "_vol"
            ].shift(1)
            frame[f"volavg_{signal.uid}"] = baseline.groupby(frame["contract_id"]).shift(1)
            frame = frame.drop(columns="_vol")

    return frame


def _cross_venue_scores(frame: pd.DataFrame, params: dict[str, Any]) -> pd.Series:
    """Score contracts by disagreement between venues on the same event.

    Titles are normalized to a token set and matched by Jaccard overlap. This
    is deliberately conservative: a weak match produces no trade rather than a
    speculative one.
    """
    import re
    from collections import defaultdict

    min_divergence = float(params["min_divergence"])
    min_similarity = float(params["min_title_similarity"])

    stop = {"will", "the", "a", "an", "be", "in", "on", "by", "to", "of", "for", "at", "is"}

    def tokens(title: str) -> frozenset[str]:
        words = re.findall(r"[a-z0-9]+", str(title).lower())
        return frozenset(w for w in words if w not in stop and len(w) > 2)

    latest = (
        frame.sort_values("ts")
        .groupby(["contract_id", "venue"], as_index=False)
        .last()[["contract_id", "venue", "title", "yes_price", "ts"]]
    )
    by_venue: dict[str, list] = defaultdict(list)
    for row in latest.to_dict("records"):
        by_venue[row["venue"]].append((tokens(row["title"]), row))

    # Two quotes only describe the same event if they were taken at roughly
    # the same time. Without this, a 2022 Kalshi contract can "match" a 2026
    # Polymarket one on title tokens alone and produce a meaningless trade.
    max_gap = pd.Timedelta(days=int(params.get("max_pair_age_days", 7)))

    if len(by_venue) < 2:
        return pd.Series(0.0, index=frame.index)

    venue_a, venue_b = list(by_venue)[:2]
    divergence: dict[int, float] = {}

    for tokens_a, row_a in by_venue[venue_a]:
        if not tokens_a:
            continue
        best_score, best_row = 0.0, None
        for tokens_b, row_b in by_venue[venue_b]:
            if not tokens_b:
                continue
            if abs(row_b["ts"] - row_a["ts"]) > max_gap:
                continue
            union = len(tokens_a | tokens_b)
            if not union:
                continue
            similarity = len(tokens_a & tokens_b) / union
            if similarity > best_score:
                best_score, best_row = similarity, row_b
        if best_row is not None and best_score >= min_similarity:
            gap = best_row["yes_price"] - row_a["yes_price"]
            if abs(gap) >= min_divergence:
                # The other venue prices this event higher, so `row_a` is the
                # cheap side: buy YES there and sell YES on the rich side.
                divergence[row_a["contract_id"]] = float(np.sign(gap))
                divergence[best_row["contract_id"]] = float(-np.sign(gap))

    return frame["contract_id"].map(divergence).fillna(0.0)


def score_signals(frame: pd.DataFrame, plan: StrategyPlan) -> tuple[pd.DataFrame, list[str]]:
    """Emit one score column per signal, each in [-1, 1]."""
    columns: list[str] = []

    for signal in plan.signals:
        params = signal.params
        column = f"score_{signal.uid}"

        if signal.block_id == "signal.momentum":
            threshold = float(params["threshold"])
            move = frame[f"mom_{signal.uid}"]
            score = np.where(move >= threshold, 1.0, np.where(move <= -threshold, -1.0, 0.0))
            frame[column] = pd.Series(score, index=frame.index).where(move.notna(), 0.0)

        elif signal.block_id == "signal.mean_reversion":
            deviation = float(params["deviation"])
            gap = frame["yes_price"] - frame[f"mean_{signal.uid}"]
            # Price above its mean -> fade downward (sell YES), and vice versa.
            score = np.where(gap >= deviation, -1.0, np.where(gap <= -deviation, 1.0, 0.0))
            frame[column] = pd.Series(score, index=frame.index).where(gap.notna(), 0.0)

        elif signal.block_id == "signal.volume_spike":
            multiple = float(params["multiple"])
            current = frame[f"volbase_{signal.uid}"]
            average = frame[f"volavg_{signal.uid}"]
            spike = (average > 0) & (current >= multiple * average)
            # Directionless on its own, so it takes its sign from where price
            # has been heading. Measured across the same window as the volume
            # baseline rather than one bar: a single-bar diff is zero far too
            # often on sparse feeds, which silently suppresses every trade.
            window_drift = frame["yes_price"] - frame.groupby("contract_id", sort=False)[
                "yes_price"
            ].shift(int(params["window"]))
            frame[column] = np.where(spike, np.sign(window_drift).fillna(0.0), 0.0)

        elif signal.block_id == "signal.favorite_longshot":
            longshot_max = float(params["longshot_max"])
            favorite_min = float(params["favorite_min"])
            price = frame["yes_price"]
            frame[column] = np.where(
                price <= longshot_max, -1.0, np.where(price >= favorite_min, 1.0, 0.0)
            )

        elif signal.block_id == "signal.cross_venue":
            frame[column] = _cross_venue_scores(frame, params)

        else:
            frame[column] = 0.0

        columns.append(column)

    return frame, columns


def combine_scores(frame: pd.DataFrame, columns: list[str], plan: StrategyPlan) -> pd.DataFrame:
    mode = plan.combine.params.get("mode", "all")
    threshold = float(plan.combine.params.get("threshold", 0.5))
    scores = frame[columns]

    if mode == "all":
        # Every signal must be non-zero and share a sign.
        positive = (scores > 0).all(axis=1)
        negative = (scores < 0).all(axis=1)
        frame["direction"] = np.where(positive, 1, np.where(negative, -1, 0))
        frame["conviction"] = scores.abs().mean(axis=1).where(frame["direction"] != 0, 0.0)

    elif mode == "any":
        total = scores.sum(axis=1)
        frame["direction"] = np.sign(total).astype(int)
        frame["conviction"] = scores.abs().max(axis=1).where(frame["direction"] != 0, 0.0)

    else:  # weighted
        weights = np.array([b.weight for b in plan.signals], dtype=float)
        if weights.sum() == 0:
            weights = np.ones(len(columns))
        weights = weights / weights.sum()
        blended = (scores * weights).sum(axis=1)
        frame["direction"] = np.where(
            blended >= threshold, 1, np.where(blended <= -threshold, -1, 0)
        )
        frame["conviction"] = blended.abs()

    return frame


# --------------------------------------------------------------------------
# Trade construction
# --------------------------------------------------------------------------


def build_trades(frame: pd.DataFrame, plan: StrategyPlan) -> pd.DataFrame:
    """Turn entry decisions into a trade ledger with realized P&L."""
    entries = frame[frame["direction"] != 0].copy()
    if entries.empty:
        return entries.assign(pnl=[], return_pct=[])

    max_per_contract = int(plan.execution_param("max_trades_per_contract", 1))
    entries = entries.sort_values(["contract_id", "ts"])
    entries["entry_rank"] = entries.groupby("contract_id").cumcount()
    entries = entries[entries["entry_rank"] < max_per_contract]

    exit_rule = plan.exit_rule
    stake = float(plan.execution_param("stake", 100))
    fee = float(plan.execution_param("fee_per_contract", 0.01))

    if exit_rule == "resolution":
        # Settlement pays 1 for YES, 0 for NO. Contracts without a recorded
        # outcome are dropped rather than guessed at.
        entries = entries[entries["resolution"].isin(["YES", "NO"])].copy()
        if entries.empty:
            return entries.assign(pnl=[], return_pct=[])
        entries["exit_price"] = (entries["resolution"] == "YES").astype(float)
        entries["exit_ts"] = entries["close_at"]
        entries["exit_kind"] = "resolution"
    else:
        horizon = int(plan.execution_param("horizon", 4))
        source = frame.sort_values(["contract_id", "ts"])
        future_price = source.groupby("contract_id", sort=False)["yes_price"].shift(-horizon)
        future_ts = source.groupby("contract_id", sort=False)["ts"].shift(-horizon)
        entries["exit_price"] = future_price.reindex(entries.index)
        entries["exit_ts"] = future_ts.reindex(entries.index)
        entries["exit_kind"] = "horizon"
        # No exit observation means the path ended; the trade is unrealizable.
        entries = entries[entries["exit_price"].notna()]

    if entries.empty:
        return entries.assign(pnl=[], return_pct=[])

    price = entries["yes_price"]
    exit_price = entries["exit_price"]
    direction = entries["direction"]

    # Buying YES costs `price`; buying NO costs `1 - price`. The fee is
    # charged in probability points against whichever side is bought.
    cost = np.where(direction > 0, price, 1.0 - price) + fee
    payoff = np.where(direction > 0, exit_price, 1.0 - exit_price)

    cost = np.clip(cost, 1e-6, None)
    entries["entry_cost"] = cost
    entries["payoff"] = payoff
    entries["return_pct"] = (payoff - cost) / cost
    entries["pnl"] = stake * entries["return_pct"]
    entries["side"] = np.where(direction > 0, "YES", "NO")
    entries["stake"] = stake
    entries["won"] = entries["payoff"] > entries["entry_cost"]

    return entries.sort_values("ts").reset_index(drop=True)


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


def run_backtest(
    plan: StrategyPlan,
    frames: dict[str, pd.DataFrame] | None = None,
    progress: ProgressFn | None = None,
    in_sample_fraction: float = 0.6,
    folds: int = 5,
) -> BacktestResult:
    def emit(stage: str, **payload: Any) -> None:
        if progress:
            progress({"stage": stage, **payload})

    emit("loading", message="Loading historical contracts")
    frames = frames or load_frames()

    emit("universe", message="Applying universe filters")
    candidates, funnel = build_candidates(plan, frames)

    if isinstance(candidates, pd.DataFrame) and candidates.empty:
        return _empty_result(plan, funnel, "No contracts survived the universe filters.")

    emit(
        "universe_done",
        message="Universe resolved",
        contracts=int(candidates["contract_id"].nunique()),
        observations=int(len(candidates)),
        funnel=funnel,
    )

    # Catch "this signal physically cannot fire on this data" before spending
    # the run, so an empty result comes with a reason attached.
    emit("feasibility", message="Checking data adequacy")
    issues = feasibility.check(plan, candidates)
    if feasibility.blocking(issues):
        return _empty_result(
            plan,
            funnel,
            issues[0]["detail"],
            evaluated=int(len(candidates)),
            feasibility=issues,
        )

    emit("features", message="Computing backward-looking features")
    frame = compute_features(candidates, plan)

    emit("signals", message="Scoring signals")
    frame, score_columns = score_signals(frame, plan)
    frame = combine_scores(frame, score_columns, plan)

    fired = int((frame["direction"] != 0).sum())
    emit(
        "signals_done",
        message="Signals scored",
        evaluated=int(len(frame)),
        fired=fired,
    )

    emit("trades", message="Constructing trades")
    trades = build_trades(frame, plan)

    if trades.empty:
        return _empty_result(
            plan,
            funnel,
            "The strategy evaluated contracts but never opened a position. "
            "Loosen the signal thresholds or the combination rule.",
            evaluated=int(len(frame)),
        )

    # Stream a sampled equity curve so the UI can animate the run building.
    equity = trades["pnl"].cumsum()
    step = max(1, len(trades) // 60)
    for i in range(0, len(trades), step):
        row = trades.iloc[i]
        emit(
            "trade",
            index=int(i),
            total=int(len(trades)),
            ts=row["ts"].isoformat() if pd.notna(row["ts"]) else None,
            venue=row["venue"],
            category=row["category"],
            side=row["side"],
            entry=float(row["yes_price"]),
            pnl=float(row["pnl"]),
            equity=float(equity.iloc[i]),
            title=str(row.get("title") or "")[:90],
        )

    emit("metrics", message="Computing performance metrics")
    summary = metrics_mod.summarize(trades, plan)

    emit("validation", message="Running walk-forward validation")
    validation = metrics_mod.walk_forward(trades, folds=folds)
    split = metrics_mod.in_out_of_sample(trades, in_sample_fraction=in_sample_fraction)
    summary["walk_forward"] = validation
    summary["sample_split"] = split

    emit("baselines", message="Comparing against naive baselines")
    summary["baselines"] = baseline_mod.compare(frame, trades, plan)

    emit("safeguards", message="Running overfitting safeguards")
    warnings = overfitting.evaluate(plan, trades, summary, frame)
    # Non-blocking feasibility notes (e.g. "fires on few contracts") belong
    # alongside the overfitting warnings, since both qualify the result.
    summary["warnings"] = issues + warnings
    summary["plan_warnings"] = plan.warnings

    diagnostics = {
        "funnel": funnel,
        "evaluated_observations": int(len(frame)),
        "signals_fired": fired,
        "degrees_of_freedom": plan.degrees_of_freedom,
        "exit_rule": plan.exit_rule,
        "data_window": {
            "start": frame["ts"].min().isoformat() if not frame.empty else None,
            "end": frame["ts"].max().isoformat() if not frame.empty else None,
        },
    }

    emit("done", message="Backtest complete", trades=int(len(trades)))
    return BacktestResult(plan.name, trades, summary, diagnostics)


def _empty_result(
    plan: StrategyPlan,
    funnel: list[dict],
    reason: str,
    evaluated: int = 0,
    feasibility: list[dict] | None = None,
) -> BacktestResult:
    warnings = list(feasibility) if feasibility else [
        {
            "level": "error",
            "code": "no_trades",
            "title": "No trades generated",
            "detail": reason,
        }
    ]
    return BacktestResult(
        plan_name=plan.name,
        trades=pd.DataFrame(),
        summary={
            "trade_count": 0,
            "empty_reason": reason,
            "warnings": warnings,
            "plan_warnings": plan.warnings,
        },
        diagnostics={
            "funnel": funnel,
            "evaluated_observations": evaluated,
            "degrees_of_freedom": plan.degrees_of_freedom,
            "exit_rule": plan.exit_rule,
        },
    )

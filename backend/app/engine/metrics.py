"""Performance metrics, walk-forward folds, and the in/out-of-sample split."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.engine.compile import StrategyPlan


def _safe(value: Any) -> Any:
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if np.isnan(value) else float(value)
    if isinstance(value, float) and np.isnan(value):
        return None
    return value


def core_stats(trades: pd.DataFrame) -> dict[str, Any]:
    """Headline numbers for a set of trades."""
    if trades.empty:
        return {"trade_count": 0}

    returns = trades["return_pct"]
    pnl = trades["pnl"]
    equity = pnl.cumsum()
    peak = equity.cummax()
    drawdown = equity - peak
    staked = float(trades["stake"].sum())

    wins = returns[returns > 0]
    losses = returns[returns <= 0]

    # Per-trade Sharpe, not annualized: these datasets span very different
    # horizons (intraday Polymarket paths vs multi-week Kalshi holds), so an
    # annualization factor would imply a precision the data does not support.
    sharpe = float(returns.mean() / returns.std()) if returns.std() > 0 else None

    return {
        "trade_count": int(len(trades)),
        "win_rate": float((returns > 0).mean()),
        "total_pnl": float(pnl.sum()),
        "total_staked": staked,
        "return_on_stake": float(pnl.sum() / staked) if staked else None,
        "avg_return_pct": float(returns.mean()),
        "median_return_pct": float(returns.median()),
        "return_std": float(returns.std()) if len(returns) > 1 else None,
        "sharpe_per_trade": sharpe,
        "max_drawdown": float(drawdown.min()) if len(drawdown) else 0.0,
        "max_drawdown_pct": (
            float(drawdown.min() / peak.max()) if peak.max() and peak.max() > 0 else None
        ),
        "best_trade": float(pnl.max()),
        "worst_trade": float(pnl.min()),
        "avg_win": float(wins.mean()) if len(wins) else None,
        "avg_loss": float(losses.mean()) if len(losses) else None,
        "profit_factor": (
            float(pnl[pnl > 0].sum() / abs(pnl[pnl < 0].sum()))
            if (pnl < 0).any() and abs(pnl[pnl < 0].sum()) > 0
            else None
        ),
        "unique_contracts": int(trades["contract_id"].nunique()),
    }


def _group_breakdown(
    trades: pd.DataFrame, column: str, label: str, ordered: bool = False
) -> list[dict[str, Any]]:
    """Summarize trades by one dimension.

    ``ordered`` keeps the grouping key's own order instead of ranking by P&L.
    Time-to-resolution, price band and calendar period are ordinal — reading
    the shape across the axis matters more than seeing the winner first.
    """
    if trades.empty or column not in trades:
        return []
    grouped = trades.groupby(column, dropna=False, observed=True, sort=True)
    rows = []
    for key, block in grouped:
        rows.append(
            {
                label: str(key),
                "trades": int(len(block)),
                "win_rate": float((block["return_pct"] > 0).mean()),
                "total_pnl": float(block["pnl"].sum()),
                "avg_return_pct": float(block["return_pct"].mean()),
                "share_of_pnl": None,
            }
        )
    total = sum(abs(r["total_pnl"]) for r in rows) or 1.0
    for row in rows:
        row["share_of_pnl"] = float(abs(row["total_pnl"]) / total)
    if ordered:
        return rows
    return sorted(rows, key=lambda r: r["total_pnl"], reverse=True)


def equity_curve(trades: pd.DataFrame, max_points: int = 300) -> list[dict[str, Any]]:
    if trades.empty:
        return []
    ordered = trades.sort_values("ts").reset_index(drop=True)
    equity = ordered["pnl"].cumsum()
    step = max(1, len(ordered) // max_points)
    points = []
    for i in range(0, len(ordered), step):
        row = ordered.iloc[i]
        points.append(
            {
                "index": int(i),
                "ts": row["ts"].isoformat() if pd.notna(row["ts"]) else None,
                "equity": float(equity.iloc[i]),
                "pnl": float(row["pnl"]),
            }
        )
    last = len(ordered) - 1
    if points and points[-1]["index"] != last:
        points.append(
            {
                "index": int(last),
                "ts": ordered.iloc[last]["ts"].isoformat()
                if pd.notna(ordered.iloc[last]["ts"])
                else None,
                "equity": float(equity.iloc[last]),
                "pnl": float(ordered.iloc[last]["pnl"]),
            }
        )
    return points


def summarize(trades: pd.DataFrame, plan: StrategyPlan) -> dict[str, Any]:
    summary = core_stats(trades)
    summary["by_category"] = _group_breakdown(trades, "category", "category")
    summary["by_venue"] = _group_breakdown(trades, "venue", "venue")
    summary["by_side"] = _group_breakdown(trades, "side", "side")
    summary["equity_curve"] = equity_curve(trades)

    if not trades.empty:
        # Time-to-resolution buckets: the band where edge concentrates is the
        # single most actionable tuning hint, so it is always computed.
        bucketed = trades.copy()
        bins = [-np.inf, 1, 3, 7, 30, 90, np.inf]
        labels = ["<1d", "1-3d", "3-7d", "7-30d", "30-90d", "90d+"]
        bucketed["ttr_bucket"] = pd.cut(
            bucketed["days_to_resolution"], bins=bins, labels=labels
        )
        summary["by_time_to_resolution"] = _group_breakdown(
            bucketed.dropna(subset=["ttr_bucket"]), "ttr_bucket", "bucket", ordered=True
        )

        price_bins = [0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
        price_labels = ["0-10c", "10-25c", "25-50c", "50-75c", "75-90c", "90c+"]
        bucketed["price_bucket"] = pd.cut(
            bucketed["yes_price"], bins=price_bins, labels=price_labels, include_lowest=True
        )
        summary["by_entry_price"] = _group_breakdown(
            bucketed.dropna(subset=["price_bucket"]), "price_bucket", "bucket", ordered=True
        )

        monthly = trades.copy()
        monthly["period"] = monthly["ts"].dt.strftime("%Y-%m")
        summary["by_period"] = _group_breakdown(monthly, "period", "period", ordered=True)

    return summary


def in_out_of_sample(trades: pd.DataFrame, in_sample_fraction: float = 0.6) -> dict[str, Any]:
    """Chronological hold-out.

    The split is by time, never at random: a random split would let a trade
    from after the hold-out boundary inform the in-sample period, which is the
    classic way backtests leak.
    """
    if trades.empty:
        return {"available": False, "reason": "no trades"}
    if len(trades) < 10:
        return {
            "available": False,
            "reason": f"only {len(trades)} trades — too few to split meaningfully",
        }

    ordered = trades.sort_values("ts").reset_index(drop=True)
    cut = int(len(ordered) * in_sample_fraction)
    if cut < 3 or len(ordered) - cut < 3:
        return {"available": False, "reason": "not enough trades on both sides of the split"}

    in_sample = ordered.iloc[:cut]
    out_sample = ordered.iloc[cut:]

    is_stats = core_stats(in_sample)
    oos_stats = core_stats(out_sample)

    degradation = None
    if is_stats.get("avg_return_pct") not in (None, 0):
        degradation = float(
            1 - (oos_stats["avg_return_pct"] / is_stats["avg_return_pct"])
            if is_stats["avg_return_pct"] != 0
            else 0
        )

    return {
        "available": True,
        "in_sample_fraction": in_sample_fraction,
        "split_ts": ordered.iloc[cut]["ts"].isoformat()
        if pd.notna(ordered.iloc[cut]["ts"])
        else None,
        "in_sample": is_stats,
        "out_of_sample": oos_stats,
        "degradation": degradation,
    }


def walk_forward(trades: pd.DataFrame, folds: int = 5) -> dict[str, Any]:
    """Sequential time folds.

    A single backtest window can be a fluke. Splitting the timeline into
    consecutive blocks and reporting each one separately shows whether the
    edge persisted or came from one lucky stretch.
    """
    if trades.empty:
        return {"available": False, "reason": "no trades"}
    if len(trades) < folds * 3:
        return {
            "available": False,
            "reason": f"{len(trades)} trades is too few for {folds} folds "
            f"(need at least {folds * 3})",
        }

    ordered = trades.sort_values("ts").reset_index(drop=True)
    chunks = np.array_split(ordered.index.values, folds)

    results = []
    for i, index in enumerate(chunks):
        block = ordered.loc[index]
        if block.empty:
            continue
        stats = core_stats(block)
        results.append(
            {
                "fold": i + 1,
                "start": block["ts"].min().isoformat() if pd.notna(block["ts"].min()) else None,
                "end": block["ts"].max().isoformat() if pd.notna(block["ts"].max()) else None,
                "trades": stats["trade_count"],
                "win_rate": stats["win_rate"],
                "total_pnl": stats["total_pnl"],
                "avg_return_pct": stats["avg_return_pct"],
                "profitable": bool(stats["total_pnl"] > 0),
            }
        )

    profitable = sum(1 for r in results if r["profitable"])
    returns = [r["avg_return_pct"] for r in results]

    return {
        "available": True,
        "folds": results,
        "profitable_folds": profitable,
        "total_folds": len(results),
        "consistency": float(profitable / len(results)) if results else 0.0,
        "return_dispersion": float(np.std(returns)) if len(returns) > 1 else None,
    }

"""Tests for the invariants that matter.

The first class of test here is the important one: a backtester that leaks
future information is worse than useless, because it is confidently wrong.
Those tests use hand-built frames with a known answer rather than the shipped
dataset, so a data refresh cannot quietly turn them green.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.engine import baselines, feasibility, metrics, overfitting
from app.engine.backtest import (
    build_trades,
    combine_scores,
    compute_features,
    interval_volume,
    run_backtest,
    score_signals,
)
from app.engine.compile import CompileError, compile_graph

EXEC_HORIZON = {
    "block_id": "execution.position",
    "params": {
        "exit_rule": "horizon",
        "horizon": 1,
        "stake": 100,
        "fee_per_contract": 0.0,
        "max_trades_per_contract": 5,
    },
}


def _frame(rows: list[dict]) -> pd.DataFrame:
    """Build a candidate frame shaped like the engine expects."""
    frame = pd.DataFrame(rows)
    frame["ts"] = pd.to_datetime(frame["ts"], utc=True)
    defaults = {
        "venue": "kalshi",
        "category": "Test",
        "title": "Test contract",
        "resolution": None,
        "obs_volume": np.nan,
        "contract_volume": np.nan,
        "obs_liquidity": np.nan,
        "contract_liquidity": np.nan,
        "days_to_resolution": 10.0,
        "close_at": pd.Timestamp("2030-01-01", tz="UTC"),
        "is_pre_resolution": True,
        "status": "active",
        "duration_days": 30.0,
    }
    for key, value in defaults.items():
        if key not in frame:
            frame[key] = value
    return frame.sort_values(["contract_id", "ts"]).reset_index(drop=True)


# --------------------------------------------------------------------------
# Lookahead
# --------------------------------------------------------------------------


def test_settled_observations_never_become_entries(monkeypatch):
    """The load-bearing rule: a post-settlement quote cannot open a position.

    The frame below is the exact trap the real data sets -- a settled
    contract whose recorded price *is* its outcome. If the engine ever treats
    it as tradable it will report a perfect strategy.
    """
    contracts = pd.DataFrame(
        [
            {
                "id": 1,
                "contract_key": "kalshi:SETTLED",
                "venue": "kalshi",
                "category": "Test",
                "resolution": "YES",
                "close_at": pd.Timestamp("2022-06-01", tz="UTC"),
                "title": "Settled contract",
                "volume": 1000.0,
                "liquidity": 100.0,
                "duration_days": 30.0,
                "status": "finalized",
            }
        ]
    )
    observations = pd.DataFrame(
        [
            {
                "id": 1,
                "contract_id": 1,
                "ts": pd.Timestamp("2022-06-30", tz="UTC"),
                "yes_price": 0.99,  # this is the settlement value
                "yes_bid": 0.99,
                "yes_ask": 1.0,
                "volume": 1000.0,
                "open_interest": None,
                "liquidity": 100.0,
                "is_pre_resolution": False,
                "source_dataset": "test",
                "contract_key": "kalshi:SETTLED",
                "venue": "kalshi",
                "category": "Test",
                "resolution": "YES",
                "close_at": pd.Timestamp("2022-06-01", tz="UTC"),
            }
        ]
    )

    plan = compile_graph(
        {
            "name": "would-be-perfect",
            "blocks": [
                {
                    "block_id": "signal.favorite_longshot",
                    "params": {"longshot_max": 0.15, "favorite_min": 0.85},
                },
                {
                    "block_id": "execution.position",
                    "params": {"exit_rule": "resolution", "stake": 100},
                },
            ],
        }
    )
    result = run_backtest(plan, frames={"contracts": contracts, "observations": observations})
    assert result.trades.empty, "engine entered on a settled quote — lookahead leak"


def test_features_do_not_read_forward():
    """Momentum at time t must not change when later prices change."""
    base = [
        {"contract_id": 1, "ts": f"2026-01-0{i} 00:00:00", "yes_price": p}
        for i, p in enumerate([0.40, 0.45, 0.50, 0.55], start=1)
    ]
    plan = compile_graph(
        {
            "name": "m",
            "blocks": [
                {"block_id": "signal.momentum", "params": {"lookback": 1, "threshold": 0.01}},
                EXEC_HORIZON,
            ],
        }
    )
    original = compute_features(_frame(base), plan)

    mutated_rows = list(base)
    mutated_rows[-1] = {**mutated_rows[-1], "yes_price": 0.99}
    mutated = compute_features(_frame(mutated_rows), plan)

    uid = plan.signals[0].uid
    # Every row before the changed one must be untouched.
    pd.testing.assert_series_equal(
        original[f"mom_{uid}"].iloc[:-1],
        mutated[f"mom_{uid}"].iloc[:-1],
        check_names=False,
    )


# --------------------------------------------------------------------------
# P&L arithmetic
# --------------------------------------------------------------------------


def test_yes_trade_pnl_is_correct():
    """Buy YES at 0.40, exit at 0.60 -> +50% on cost."""
    plan = compile_graph(
        {"name": "p", "blocks": [
            {"block_id": "signal.momentum", "params": {"lookback": 1, "threshold": 0.01}},
            EXEC_HORIZON,
        ]},
    )
    frame = _frame(
        [
            {"contract_id": 1, "ts": "2026-01-01", "yes_price": 0.30},
            {"contract_id": 1, "ts": "2026-01-02", "yes_price": 0.40},
            {"contract_id": 1, "ts": "2026-01-03", "yes_price": 0.60},
        ]
    )
    frame = compute_features(frame, plan)
    frame, columns = score_signals(frame, plan)
    frame = combine_scores(frame, columns, plan)
    trades = build_trades(frame, plan)

    entry = trades[trades["yes_price"] == 0.40].iloc[0]
    assert entry["side"] == "YES"
    assert entry["return_pct"] == pytest.approx((0.60 - 0.40) / 0.40)
    assert entry["pnl"] == pytest.approx(50.0)


def test_no_side_pnl_and_fees():
    """Buy NO at YES=0.70 (cost 0.30 + fee), exit at YES=0.50 (payoff 0.50)."""
    plan = compile_graph(
        {"name": "p", "blocks": [
            {"block_id": "signal.mean_reversion", "params": {"window": 2, "deviation": 0.01}},
            {"block_id": "execution.position", "params": {
                "exit_rule": "horizon", "horizon": 1, "stake": 100,
                "fee_per_contract": 0.02, "max_trades_per_contract": 5}},
        ]},
    )
    frame = _frame(
        [
            {"contract_id": 1, "ts": "2026-01-01", "yes_price": 0.50},
            {"contract_id": 1, "ts": "2026-01-02", "yes_price": 0.70},
            {"contract_id": 1, "ts": "2026-01-03", "yes_price": 0.50},
        ]
    )
    frame = compute_features(frame, plan)
    frame, columns = score_signals(frame, plan)
    frame = combine_scores(frame, columns, plan)
    trades = build_trades(frame, plan)

    entry = trades[trades["yes_price"] == 0.70].iloc[0]
    assert entry["side"] == "NO"
    expected_cost = (1 - 0.70) + 0.02
    assert entry["entry_cost"] == pytest.approx(expected_cost)
    assert entry["return_pct"] == pytest.approx(((1 - 0.50) - expected_cost) / expected_cost)


def test_resolution_exit_pays_zero_or_one():
    plan = compile_graph(
        {"name": "r", "blocks": [
            {"block_id": "signal.favorite_longshot",
             "params": {"longshot_max": 0.15, "favorite_min": 0.85}},
            {"block_id": "execution.position",
             "params": {"exit_rule": "resolution", "stake": 100, "fee_per_contract": 0.0}},
        ]},
    )
    frame = _frame(
        [
            {"contract_id": 1, "ts": "2026-01-01", "yes_price": 0.90, "resolution": "YES"},
            {"contract_id": 2, "ts": "2026-01-01", "yes_price": 0.90, "resolution": "NO"},
        ]
    )
    frame = compute_features(frame, plan)
    frame, columns = score_signals(frame, plan)
    frame = combine_scores(frame, columns, plan)
    trades = build_trades(frame, plan)

    assert set(trades["exit_price"]) == {0.0, 1.0}
    winner = trades[trades["contract_id"] == 1].iloc[0]
    loser = trades[trades["contract_id"] == 2].iloc[0]
    assert winner["pnl"] > 0 and loser["pnl"] < 0


def test_trades_without_an_exit_are_dropped():
    """The final observation of a path has no horizon exit and must not trade."""
    plan = compile_graph(
        {"name": "x", "blocks": [
            {"block_id": "signal.momentum", "params": {"lookback": 1, "threshold": 0.01}},
            EXEC_HORIZON,
        ]},
    )
    frame = _frame(
        [
            {"contract_id": 1, "ts": "2026-01-01", "yes_price": 0.30},
            {"contract_id": 1, "ts": "2026-01-02", "yes_price": 0.45},
        ]
    )
    frame = compute_features(frame, plan)
    frame, columns = score_signals(frame, plan)
    frame = combine_scores(frame, columns, plan)
    trades = build_trades(frame, plan)
    assert trades.empty


# --------------------------------------------------------------------------
# Compiler
# --------------------------------------------------------------------------


def test_strategy_without_signal_is_rejected():
    with pytest.raises(CompileError, match="at least one signal"):
        compile_graph({"name": "n", "blocks": [{"block_id": "universe.venue", "params": {}}]})


def test_unknown_block_is_rejected():
    with pytest.raises(CompileError, match="unknown block"):
        compile_graph({"name": "n", "blocks": [{"block_id": "signal.nonsense", "params": {}}]})


def test_empty_price_band_is_rejected():
    with pytest.raises(CompileError, match="Price band is empty"):
        compile_graph(
            {"name": "n", "blocks": [
                {"block_id": "universe.price_band",
                 "params": {"min_price": 0.8, "max_price": 0.2}},
                {"block_id": "signal.momentum", "params": {}},
            ]},
        )


def test_params_are_clamped_to_declared_bounds():
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "signal.momentum", "params": {"lookback": 9999, "threshold": -5}},
        ]},
    )
    assert plan.signals[0].params["lookback"] == 48
    assert plan.signals[0].params["threshold"] == 0.005


def test_missing_combine_and_execution_get_defaults():
    plan = compile_graph(
        {"name": "n", "blocks": [{"block_id": "signal.momentum", "params": {}}]}
    )
    assert plan.combine is not None and plan.execution is not None
    assert len(plan.warnings) == 2


def test_degrees_of_freedom_counts_weights():
    graph = {
        "name": "n",
        "blocks": [
            {"block_id": "signal.momentum", "params": {}, "weight": 2.0},
            {"block_id": "signal.mean_reversion", "params": {}, "weight": 1.0},
            {"block_id": "combine.logic", "params": {"mode": "weighted"}},
        ],
    }
    weighted = compile_graph(graph)
    graph["blocks"][2]["params"] = {"mode": "all"}
    unweighted = compile_graph(graph)
    # Weighted mode adds one tunable weight per signal.
    assert weighted.degrees_of_freedom == unweighted.degrees_of_freedom + 2


# --------------------------------------------------------------------------
# Safeguards
# --------------------------------------------------------------------------


def _synthetic_trades(count: int, mean_return: float, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    returns = rng.normal(mean_return, 0.05, count)
    return pd.DataFrame(
        {
            "contract_id": range(count),
            "ts": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
            "return_pct": returns,
            "pnl": returns * 100,
            "stake": 100.0,
            "category": ["A"] * count,
            "venue": ["kalshi"] * count,
            "side": ["YES"] * count,
            "yes_price": 0.5,
            "entry_cost": 0.5,
            "payoff": 0.5,
            "days_to_resolution": 5.0,
        }
    )


def test_tiny_sample_raises_an_error_warning():
    trades = _synthetic_trades(8, 0.10)
    plan = compile_graph({"name": "n", "blocks": [{"block_id": "signal.momentum", "params": {}}]})
    summary = metrics.summarize(trades, plan)
    warnings = overfitting.evaluate(plan, trades, summary, trades)
    codes = {w["code"]: w["level"] for w in warnings}
    assert codes.get("sample_size") == "error"


def test_over_parameterization_fires_when_knobs_exceed_data():
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "universe.time_to_resolution", "params": {}},
            {"block_id": "universe.price_band", "params": {}},
            {"block_id": "universe.liquidity", "params": {}},
            {"block_id": "signal.momentum", "params": {}},
            {"block_id": "signal.mean_reversion", "params": {}},
        ]},
    )
    trades = _synthetic_trades(40, 0.05)
    summary = metrics.summarize(trades, plan)
    warnings = overfitting.evaluate(plan, trades, summary, trades)
    assert any(w["code"] == "over_parameterization" for w in warnings)


def test_concentration_warning_fires():
    trades = _synthetic_trades(60, 0.0)
    # One category carries essentially all the profit.
    trades.loc[:50, "category"] = "Boring"
    trades.loc[:50, "pnl"] = 0.01
    trades.loc[51:, "category"] = "Jackpot"
    trades.loc[51:, "pnl"] = 500.0
    plan = compile_graph({"name": "n", "blocks": [{"block_id": "signal.momentum", "params": {}}]})
    summary = metrics.summarize(trades, plan)
    warnings = overfitting.evaluate(plan, trades, summary, trades)
    assert any(w["code"] == "category_concentration" for w in warnings)


def test_walk_forward_splits_chronologically():
    trades = _synthetic_trades(50, 0.02)
    validation = metrics.walk_forward(trades, folds=5)
    assert validation["available"] and validation["total_folds"] == 5
    starts = [fold["start"] for fold in validation["folds"]]
    assert starts == sorted(starts), "folds must be in time order"


def test_in_out_of_sample_split_is_by_time_not_random():
    trades = _synthetic_trades(50, 0.02)
    split = metrics.in_out_of_sample(trades, in_sample_fraction=0.6)
    assert split["available"]
    assert split["in_sample"]["trade_count"] == 30
    assert split["out_of_sample"]["trade_count"] == 20


def test_health_score_penalizes_errors():
    clean = overfitting.health_score([])
    bad = overfitting.health_score([{"level": "error"}, {"level": "warning"}])
    assert clean["score"] == 100 and clean["verdict"] == "Holds up"
    assert bad["score"] < clean["score"]


# --------------------------------------------------------------------------
# Feasibility
# --------------------------------------------------------------------------


def test_feasibility_flags_path_signal_without_a_path():
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "signal.momentum", "params": {"lookback": 4}},
            EXEC_HORIZON,
        ]},
    )
    single_point = _frame(
        [{"contract_id": i, "ts": "2026-01-01", "yes_price": 0.5} for i in range(20)]
    )
    issues = feasibility.check(plan, single_point)
    assert feasibility.blocking(issues)
    assert any(i["code"] == "insufficient_path" for i in issues)


def test_feasibility_flags_cross_venue_without_time_overlap():
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "universe.venue", "params": {"venues": ["kalshi", "polymarket"]}},
            {"block_id": "signal.cross_venue", "params": {}},
            EXEC_HORIZON,
        ]},
    )
    frame = _frame(
        [
            {"contract_id": 1, "ts": "2022-01-01", "yes_price": 0.5, "venue": "kalshi"},
            {"contract_id": 2, "ts": "2026-01-01", "yes_price": 0.7, "venue": "polymarket"},
        ]
    )
    issues = feasibility.check(plan, frame)
    assert any(i["code"] == "no_venue_overlap" for i in issues)


# --------------------------------------------------------------------------
# Derived data
# --------------------------------------------------------------------------


def test_cumulative_volume_is_differenced():
    frame = _frame(
        [
            {"contract_id": 1, "ts": f"2026-01-0{i}", "yes_price": 0.5, "obs_volume": v}
            for i, v in enumerate([10.0, 30.0, 35.0], start=1)
        ]
    )
    derived = interval_volume(frame)
    assert list(derived) == [0.0, 20.0, 5.0]


def test_per_interval_volume_is_left_alone():
    frame = _frame(
        [
            {"contract_id": 1, "ts": f"2026-01-0{i}", "yes_price": 0.5, "obs_volume": v}
            for i, v in enumerate([10.0, 3.0, 8.0], start=1)
        ]
    )
    derived = interval_volume(frame)
    assert list(derived) == [10.0, 3.0, 8.0]


# --------------------------------------------------------------------------
# Baselines
# --------------------------------------------------------------------------


def test_outlier_driven_baseline_is_flagged_and_downgraded():
    """A baseline mean carried by lottery tickets must not read as a hard fail.

    Buying YES on every contract in a resolution universe returns +4900% on a
    2c longshot that settles YES, so a couple of them can drag the mean above
    a sane strategy while the median trade loses everything. That is a fact
    about the sample, not evidence the strategy is worse.
    """
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "signal.momentum", "params": {}},
            {"block_id": "execution.position", "params": {"exit_rule": "resolution"}},
        ]},
    )
    trades = _synthetic_trades(40, -0.02)
    summary = metrics.summarize(trades, plan)
    summary["baselines"] = {
        "always_yes": {
            "label": "Always buy YES",
            "trade_count": 150,
            "avg_return_pct": 2.33,
            "median_return_pct": -1.0,
            "outlier_driven": True,
            "strategy_edge": -2.35,
            "beaten": False,
        },
        "strategy_avg_return_pct": -0.02,
    }
    warnings = overfitting.evaluate(plan, trades, summary, trades)
    found = next(w for w in warnings if w["code"] == "baseline_always_yes")
    assert found["level"] == "warning"
    assert "median" in found["detail"]


def test_baselines_run_on_the_same_universe():
    plan = compile_graph(
        {"name": "n", "blocks": [
            {"block_id": "signal.momentum", "params": {"lookback": 1, "threshold": 0.01}},
            EXEC_HORIZON,
        ]},
    )
    frame = _frame(
        [
            {"contract_id": c, "ts": f"2026-01-0{i}", "yes_price": 0.3 + 0.1 * i}
            for c in range(1, 6)
            for i in range(1, 4)
        ]
    )
    frame = compute_features(frame, plan)
    frame, columns = score_signals(frame, plan)
    frame = combine_scores(frame, columns, plan)
    trades = build_trades(frame, plan)

    result = baselines.compare(frame, trades, plan)
    assert result["always_yes"]["trade_count"] > 0
    assert "strategy_edge" in result["always_favorite"]

"""Normalize raw vendor datasets into Market Modeler's canonical schema.

Every row produced here comes from *real* recorded market data (see
``backend/data/raw/SOURCES.md`` for provenance and licensing). No synthetic
prices are generated anywhere in this module.

The single most important thing this module does is set
``is_pre_resolution`` on every observation.

Prediction-market datasets almost always store a contract's *settlement*
price in the same field as its trading price. Once a market resolves, its
last price is pinned to ~0 or ~1 by the settlement itself. In the Kalshi
2022 snapshot, finalized contracts average 92c when the result was YES and
5.6c when it was NO -- that field is the answer, not a tradable quote.

A backtest that treats those as entry prices reports a ~100% win rate and is
worthless. So each observation records whether it was captured while the
market was genuinely live, and the engine refuses to enter on any
observation where ``is_pre_resolution`` is false.
"""

from __future__ import annotations

import ast
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)


def _read_json(path: Path):
    """Read a vendored JSON file, transparently handling gzip.

    Raw sources are stored compressed to keep the repository light; pandas
    infers compression from the suffix on its own, but json does not.
    """
    if path.suffix == ".gz":
        import gzip

        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)
    return json.loads(path.read_text())


RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
OUT_DIR = Path(__file__).resolve().parents[2] / "data" / "curated"

# Prices at or beyond these bounds are treated as settled rather than traded.
SETTLED_HI = 0.98
SETTLED_LO = 0.02

# Kalshi statuses that mean "this contract is no longer trading".
KALSHI_TERMINAL = {"finalized", "determined", "settled", "closed", "inactive"}


@dataclass
class Normalized:
    contracts: pd.DataFrame
    observations: pd.DataFrame


def _iso(value) -> str | None:
    """Coerce assorted vendor timestamp spellings to a UTC ISO-8601 string."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.startswith("0001-01-01"):
        return None
    try:
        parsed = pd.to_datetime(text, utc=True, format="mixed")
    except (ValueError, TypeError):
        return None
    if pd.isna(parsed):
        return None
    return parsed.tz_convert(timezone.utc).isoformat()


def _cents(value) -> float | None:
    """Kalshi quotes integer cents; canonical form is a 0..1 probability."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if np.isnan(out):
        return None
    return round(out / 100.0, 6)


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(out) else out


# --------------------------------------------------------------------------
# Kalshi: dated cross-sectional snapshots
# --------------------------------------------------------------------------

KALSHI_SNAPSHOTS = {
    "kalshi_markets_2022-05-17.csv.gz": "2022-05-17T00:00:00+00:00",
    "kalshi_markets_2022-06-30.csv.gz": "2022-06-30T00:00:00+00:00",
}


def load_kalshi_snapshots() -> Normalized:
    """Two dated dumps of Kalshi's public markets endpoint.

    Because the two files are 44 days apart, a contract that was still
    trading on 2022-05-17 and had settled by 2022-06-30 gives us a genuine
    decision -> outcome pair: a real live quote, and a real result recorded
    later. Those pairs are the backbone of hold-to-resolution backtests.
    """
    contracts: dict[str, dict] = {}
    observations: list[dict] = []

    for filename, snapshot_ts in KALSHI_SNAPSHOTS.items():
        path = RAW_DIR / filename
        if not path.exists():
            log.warning("missing kalshi snapshot %s", path)
            continue
        frame = pd.read_csv(path, low_memory=False)
        source = f"kalshi_snapshot:{filename}"

        for row in frame.to_dict("records"):
            ticker = str(row.get("ticker_name") or "").strip()
            if not ticker or ticker == "nan":
                continue
            key = f"kalshi:{ticker}"
            status = str(row.get("status") or "").strip().lower()
            result = str(row.get("result") or "").strip().lower()
            resolution = {"yes": "YES", "no": "NO"}.get(result)
            is_live = status not in KALSHI_TERMINAL

            record = {
                "contract_key": key,
                "venue": "kalshi",
                "external_id": ticker,
                "title": str(row.get("title") or "").strip(),
                "category": str(row.get("category") or "Uncategorized").strip(),
                "created_at": _iso(row.get("create_date")),
                "open_at": _iso(row.get("open_date")),
                "close_at": _iso(row.get("close_date")),
                "resolution": resolution,
                "status": status,
                "volume": _num(row.get("volume")),
                "dollar_volume": _num(row.get("dollar_volume")),
                "liquidity": _num(row.get("liquidity")),
                "open_interest": _num(row.get("open_interest")),
                "source_dataset": source,
            }

            prior = contracts.get(key)
            if prior is None:
                contracts[key] = record
            else:
                # Later snapshot wins for outcome/status; keep earliest metadata.
                if resolution and not prior.get("resolution"):
                    prior["resolution"] = resolution
                    prior["status"] = status
                for field in ("volume", "dollar_volume", "liquidity", "open_interest"):
                    if record[field] is not None:
                        prior[field] = record[field]

            observations.append(
                {
                    "contract_key": key,
                    "ts": snapshot_ts,
                    "yes_price": _cents(row.get("last_price")),
                    "yes_bid": _cents(row.get("yes_bid")),
                    "yes_ask": _cents(row.get("yes_ask")),
                    "volume": _num(row.get("volume")),
                    "open_interest": _num(row.get("open_interest")),
                    "liquidity": _num(row.get("liquidity")),
                    # The decisive flag: only quotes taken while the contract
                    # was still trading are usable as entry prices.
                    "is_pre_resolution": bool(is_live),
                    "source_dataset": source,
                }
            )

    return Normalized(
        pd.DataFrame(list(contracts.values())),
        pd.DataFrame(observations),
    )


# --------------------------------------------------------------------------
# Kalshi: dense tick history
# --------------------------------------------------------------------------


def load_kalshi_ticks() -> Normalized:
    """Per-contract tick history for a sample of Kalshi markets (2024).

    Gives real intraday price paths -- the raw material for momentum and
    mean-reversion signals on Kalshi.
    """
    hist_path = RAW_DIR / "kalshi_tick_history.json.gz"
    meta_path = RAW_DIR / "kalshi_market_data.json.gz"
    if not hist_path.exists():
        return Normalized(pd.DataFrame(), pd.DataFrame())

    meta: dict[str, dict] = {}
    if meta_path.exists():
        for block in _read_json(meta_path):
            for _event, markets in block.items():
                for market in markets:
                    ticker = str(market.get("_ticker") or "").strip()
                    if ticker:
                        meta[ticker] = market

    contracts: dict[str, dict] = {}
    observations: list[dict] = []
    source = "kalshi_ticks:kalshi_tick_history.json"

    for block in _read_json(hist_path):
        for ticker, ticks in block.items():
            if not ticks:
                continue
            key = f"kalshi:{ticker}"
            info = meta.get(ticker, {})
            status = str(info.get("_status") or "active").strip().lower()
            result = str(info.get("_result") or "").strip().lower()
            close_at = _iso(info.get("_close_time"))

            contracts.setdefault(
                key,
                {
                    "contract_key": key,
                    "venue": "kalshi",
                    "external_id": ticker,
                    "title": str(info.get("_title") or info.get("_subtitle") or ticker),
                    "category": str(info.get("_category") or "").strip() or "Uncategorized",
                    "created_at": None,
                    "open_at": _iso(info.get("_open_time")),
                    "close_at": close_at,
                    "resolution": {"yes": "YES", "no": "NO"}.get(result),
                    "status": status,
                    "volume": _num(info.get("_volume")),
                    "dollar_volume": None,
                    "liquidity": _num(info.get("_liquidity")),
                    "open_interest": _num(info.get("_open_interest")),
                    "source_dataset": source,
                },
            )

            close_dt = pd.to_datetime(close_at, utc=True) if close_at else None
            for tick in ticks:
                raw_ts = tick.get("_ts")
                if not raw_ts:
                    continue
                stamp = datetime.fromtimestamp(int(raw_ts), tz=timezone.utc)
                # A tick recorded before the close time is by definition a
                # live quote, so it is safe to trade on.
                live = True if close_dt is None else stamp < close_dt
                observations.append(
                    {
                        "contract_key": key,
                        "ts": stamp.isoformat(),
                        "yes_price": _cents(tick.get("_yes_price")),
                        "yes_bid": _cents(tick.get("_yes_bid")),
                        "yes_ask": _cents(tick.get("_yes_ask")),
                        "volume": _num(tick.get("_volume")),
                        "open_interest": _num(tick.get("_open_interest")),
                        "liquidity": None,
                        "is_pre_resolution": bool(live),
                        "source_dataset": source,
                    }
                )

    return Normalized(
        pd.DataFrame(list(contracts.values())),
        pd.DataFrame(observations),
    )


# --------------------------------------------------------------------------
# Polymarket
# --------------------------------------------------------------------------


def _polymarket_resolution(outcome_prices: str) -> tuple[str | None, float | None]:
    """Derive a resolution from Polymarket's terminal outcome prices.

    A closed Polymarket market prints its outcome vector as ~[1, 0] or
    ~[0, 1]. Anything in between is an unresolved or void market, and we
    deliberately return None rather than guessing.
    """
    try:
        parsed = ast.literal_eval(str(outcome_prices))
        p_yes = float(parsed[0])
    except (ValueError, SyntaxError, TypeError, IndexError):
        return None, None
    if np.isnan(p_yes):
        return None, None
    if p_yes >= SETTLED_HI:
        return "YES", p_yes
    if p_yes <= SETTLED_LO:
        return "NO", p_yes
    return None, p_yes


def load_polymarket() -> Normalized:
    """Polymarket market metadata plus real 15-minute price snapshots."""
    markets_path = RAW_DIR / "polymarket_markets.csv.gz"
    prices_path = RAW_DIR / "polymarket_prices_15min.csv.gz"
    if not markets_path.exists():
        return Normalized(pd.DataFrame(), pd.DataFrame())

    frame = pd.read_csv(markets_path, low_memory=False)
    source_markets = "polymarket_gamma:polymarket_markets.csv"

    contracts: list[dict] = []
    live_flag: dict[str, bool] = {}

    for row in frame.to_dict("records"):
        market_id = str(row.get("market_id") or "").strip()
        if not market_id or market_id == "nan":
            continue
        key = f"polymarket:{market_id}"
        resolution, _p_yes = _polymarket_resolution(row.get("outcome_prices"))
        active = str(row.get("active")).strip() in {"1", "1.0", "True", "true"}
        live_flag[key] = active

        contracts.append(
            {
                "contract_key": key,
                "venue": "polymarket",
                "external_id": market_id,
                "title": str(row.get("question") or "").strip(),
                "category": str(row.get("category") or "Uncategorized").strip(),
                "created_at": _iso(row.get("created_date")),
                "open_at": _iso(row.get("created_date")),
                "close_at": _iso(row.get("end_date")),
                "resolution": None if active else resolution,
                "status": "active" if active else "closed",
                "volume": _num(row.get("volume")),
                "dollar_volume": _num(row.get("volume")),
                "liquidity": _num(row.get("liquidity")),
                "open_interest": None,
                "source_dataset": source_markets,
            }
        )

    observations: list[dict] = []
    if prices_path.exists():
        prices = pd.read_csv(prices_path)
        yes_only = prices[prices["outcome"].astype(str).str.lower() == "yes"]
        source_prices = "polymarket_clob:polymarket_prices_15min.csv"
        for row in yes_only.to_dict("records"):
            key = f"polymarket:{str(row.get('market_id')).strip()}"
            stamp = _iso(row.get("timestamp"))
            if stamp is None:
                continue
            observations.append(
                {
                    "contract_key": key,
                    "ts": stamp,
                    "yes_price": _num(row.get("price")),
                    "yes_bid": None,
                    "yes_ask": None,
                    "volume": None,
                    "open_interest": None,
                    "liquidity": None,
                    # These snapshots were captured while the market was
                    # open; markets already closed print a pinned price.
                    "is_pre_resolution": bool(live_flag.get(key, False)),
                    "source_dataset": source_prices,
                }
            )

    return Normalized(pd.DataFrame(contracts), pd.DataFrame(observations))


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def build() -> Normalized:
    """Merge every source into one canonical contracts/observations pair."""
    parts = [load_kalshi_snapshots(), load_kalshi_ticks(), load_polymarket()]

    contracts = pd.concat(
        [p.contracts for p in parts if not p.contracts.empty], ignore_index=True
    )
    observations = pd.concat(
        [p.observations for p in parts if not p.observations.empty], ignore_index=True
    )

    # A contract can be described by more than one source (e.g. a Kalshi
    # market appears in both a snapshot and the tick history). Prefer the
    # row that actually carries a resolution.
    contracts["_has_resolution"] = contracts["resolution"].notna().astype(int)
    contracts = (
        contracts.sort_values("_has_resolution", ascending=False)
        .drop_duplicates(subset="contract_key", keep="first")
        .drop(columns="_has_resolution")
        .reset_index(drop=True)
    )

    observations = observations.dropna(subset=["yes_price"])
    observations = observations[
        observations["contract_key"].isin(set(contracts["contract_key"]))
    ]
    observations = observations.drop_duplicates(
        subset=["contract_key", "ts", "source_dataset"]
    ).reset_index(drop=True)

    # Derived field used constantly by the engine and the UI.
    close = pd.to_datetime(contracts["close_at"], utc=True, errors="coerce")
    open_ = pd.to_datetime(contracts["open_at"], utc=True, errors="coerce")
    contracts["duration_days"] = (close - open_).dt.total_seconds() / 86400.0

    return Normalized(contracts, observations)


def write(out_dir: Path = OUT_DIR) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    data = build()
    data.contracts.to_csv(out_dir / "contracts.csv.gz", index=False, compression="gzip")
    data.observations.to_csv(
        out_dir / "observations.csv.gz", index=False, compression="gzip"
    )
    stats = {
        "contracts": int(len(data.contracts)),
        "observations": int(len(data.observations)),
        "resolved_contracts": int(data.contracts["resolution"].notna().sum()),
        "tradable_observations": int(data.observations["is_pre_resolution"].sum()),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(
            {
                "built_at": datetime.now(timezone.utc).isoformat(),
                "stats": stats,
                "venues": data.contracts["venue"].value_counts().to_dict(),
            },
            indent=2,
        )
    )
    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for name, count in write().items():
        print(f"{name:>24}: {count:,}")

"""Live vendor adapters for Kalshi and Polymarket.

These write into the same canonical shape as ``normalize.py``, so switching
from the vendored dataset to live pulls changes no downstream code.

Status: written against the vendors' published REST contracts but **not
executed against the live hosts**, because the environment this was built in
blocks both domains at the egress proxy (403 on CONNECT). Treat them as
reviewed-but-unverified until someone runs ``python -m app.ingest.live`` from
a network that can reach the vendors. Everything the app currently serves
comes from the vendored real data, not from this module.

Neither vendor requires credentials for historical reads. A Kalshi API key
only raises rate limits.
"""

from __future__ import annotations

import base64
import logging
import time
from datetime import datetime, timezone
from typing import Any, Iterable

import httpx
import pandas as pd

from app.config import settings

log = logging.getLogger(__name__)


def _sleep() -> None:
    if settings.live_request_delay_seconds > 0:
        time.sleep(settings.live_request_delay_seconds)


# --------------------------------------------------------------------------
# Kalshi
# --------------------------------------------------------------------------


def _kalshi_auth_headers(method: str, path: str) -> dict[str, str]:
    """RSA-PSS request signature, per Kalshi's API-key scheme.

    Returns empty headers when no key is configured, which is fine for the
    public historical endpoints.
    """
    if not settings.live_enabled:
        return {}
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "Kalshi API-key auth needs the 'cryptography' package: pip install cryptography"
        ) from exc

    timestamp = str(int(time.time() * 1000))
    message = f"{timestamp}{method.upper()}{path}".encode()
    private_key = serialization.load_pem_private_key(
        settings.kalshi_private_key_pem.encode(), password=None
    )
    signature = private_key.sign(
        message,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )
    return {
        "KALSHI-ACCESS-KEY": settings.kalshi_api_key_id,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode(),
        "KALSHI-ACCESS-TIMESTAMP": timestamp,
    }


def fetch_kalshi_settled(limit: int | None = None) -> list[dict[str, Any]]:
    """Page through settled Kalshi markets.

    GET /trade-api/v2/markets?status=settled
    """
    limit = limit or settings.live_max_markets
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    path = "/trade-api/v2/markets"

    with httpx.Client(timeout=30.0) as client:
        while len(out) < limit:
            params: dict[str, Any] = {"status": "settled", "limit": 200}
            if cursor:
                params["cursor"] = cursor
            response = client.get(
                f"{settings.kalshi_api_base}/markets",
                params=params,
                headers=_kalshi_auth_headers("GET", path),
            )
            response.raise_for_status()
            payload = response.json()
            batch = payload.get("markets", [])
            if not batch:
                break
            out.extend(batch)
            cursor = payload.get("cursor")
            if not cursor:
                break
            _sleep()

    return out[:limit]


def fetch_kalshi_candlesticks(
    series_ticker: str, market_ticker: str, start_ts: int, end_ts: int, period_minutes: int = 60
) -> list[dict[str, Any]]:
    """Real pre-resolution price path for one Kalshi market.

    GET /series/{series}/markets/{ticker}/candlesticks

    This is the endpoint that fixes the small-sample problem described in
    ``data/raw/SOURCES.md``: it returns quotes recorded *while the market was
    trading*, which the vendored cross-sectional snapshots cannot provide for
    already-settled contracts.
    """
    path = f"/trade-api/v2/series/{series_ticker}/markets/{market_ticker}/candlesticks"
    with httpx.Client(timeout=30.0) as client:
        response = client.get(
            f"{settings.kalshi_api_base}/series/{series_ticker}/markets/{market_ticker}/candlesticks",
            params={
                "start_ts": start_ts,
                "end_ts": end_ts,
                "period_interval": period_minutes,
            },
            headers=_kalshi_auth_headers("GET", path),
        )
        response.raise_for_status()
        return response.json().get("candlesticks", [])


def kalshi_to_canonical(
    markets: Iterable[dict[str, Any]],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Map Kalshi v2 market payloads onto contracts/observations."""
    contracts, observations = [], []
    for market in markets:
        ticker = market.get("ticker")
        if not ticker:
            continue
        key = f"kalshi:{ticker}"
        result = str(market.get("result") or "").lower()
        status = str(market.get("status") or "").lower()
        contracts.append(
            {
                "contract_key": key,
                "venue": "kalshi",
                "external_id": ticker,
                "title": market.get("title") or market.get("subtitle") or ticker,
                "category": market.get("category") or "Uncategorized",
                "created_at": None,
                "open_at": market.get("open_time"),
                "close_at": market.get("close_time"),
                "resolution": {"yes": "YES", "no": "NO"}.get(result),
                "status": status,
                "volume": market.get("volume"),
                "dollar_volume": None,
                "liquidity": market.get("liquidity"),
                "open_interest": market.get("open_interest"),
                "source_dataset": "kalshi_live:markets",
            }
        )
        # A settled market's last_price is its settlement value, so it is
        # recorded but explicitly not tradable. Same rule as the vendored path.
        observations.append(
            {
                "contract_key": key,
                "ts": datetime.now(timezone.utc).isoformat(),
                "yes_price": (market.get("last_price") or 0) / 100.0,
                "yes_bid": (market.get("yes_bid") or 0) / 100.0,
                "yes_ask": (market.get("yes_ask") or 0) / 100.0,
                "volume": market.get("volume"),
                "open_interest": market.get("open_interest"),
                "liquidity": market.get("liquidity"),
                "is_pre_resolution": status not in {"settled", "finalized", "closed"},
                "source_dataset": "kalshi_live:markets",
            }
        )
    return pd.DataFrame(contracts), pd.DataFrame(observations)


def kalshi_candles_to_observations(contract_key: str, candles: list[dict]) -> pd.DataFrame:
    """Candlesticks are by construction live quotes, so they are tradable."""
    rows = []
    for candle in candles:
        end_ts = candle.get("end_period_ts")
        price_block = candle.get("price") or {}
        close = price_block.get("close")
        if end_ts is None or close is None:
            continue
        rows.append(
            {
                "contract_key": contract_key,
                "ts": datetime.fromtimestamp(int(end_ts), tz=timezone.utc).isoformat(),
                "yes_price": float(close) / 100.0,
                "yes_bid": (candle.get("yes_bid") or {}).get("close"),
                "yes_ask": (candle.get("yes_ask") or {}).get("close"),
                "volume": candle.get("volume"),
                "open_interest": candle.get("open_interest"),
                "liquidity": None,
                "is_pre_resolution": True,
                "source_dataset": "kalshi_live:candlesticks",
            }
        )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# Polymarket
# --------------------------------------------------------------------------


def fetch_polymarket_markets(closed: bool = True, limit: int | None = None) -> list[dict]:
    """Page through Gamma markets. GET /markets?closed=true"""
    limit = limit or settings.live_max_markets
    out: list[dict] = []
    offset = 0
    with httpx.Client(timeout=30.0) as client:
        while len(out) < limit:
            response = client.get(
                f"{settings.polymarket_gamma_base}/markets",
                params={"closed": str(closed).lower(), "limit": 100, "offset": offset},
            )
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            out.extend(batch)
            offset += len(batch)
            _sleep()
    return out[:limit]


def fetch_polymarket_price_history(
    clob_token_id: str, start_ts: int, end_ts: int, fidelity_minutes: int = 60
) -> list[dict]:
    """GET /prices-history — real intraday path for one CLOB token."""
    with httpx.Client(timeout=30.0) as client:
        response = client.get(
            f"{settings.polymarket_clob_base}/prices-history",
            params={
                "market": clob_token_id,
                "startTs": start_ts,
                "endTs": end_ts,
                "fidelity": fidelity_minutes,
            },
        )
        response.raise_for_status()
        return response.json().get("history", [])


def polymarket_to_canonical(markets: Iterable[dict]) -> pd.DataFrame:
    from app.ingest.normalize import _polymarket_resolution

    contracts = []
    for market in markets:
        market_id = str(market.get("id") or "")
        if not market_id:
            continue
        active = bool(market.get("active")) and not bool(market.get("closed"))
        resolution, _ = _polymarket_resolution(market.get("outcomePrices"))
        contracts.append(
            {
                "contract_key": f"polymarket:{market_id}",
                "venue": "polymarket",
                "external_id": market_id,
                "title": market.get("question") or "",
                "category": market.get("category") or "Uncategorized",
                "created_at": market.get("createdAt"),
                "open_at": market.get("startDate") or market.get("createdAt"),
                "close_at": market.get("endDate"),
                "resolution": None if active else resolution,
                "status": "active" if active else "closed",
                "volume": market.get("volume"),
                "dollar_volume": market.get("volume"),
                "liquidity": market.get("liquidity"),
                "open_interest": None,
                "source_dataset": "polymarket_live:gamma",
            }
        )
    return pd.DataFrame(contracts)


if __name__ == "__main__":  # pragma: no cover - operational entry point
    logging.basicConfig(level=logging.INFO)
    print("Kalshi settled sample:", len(fetch_kalshi_settled(limit=10)))
    print("Polymarket closed sample:", len(fetch_polymarket_markets(limit=10)))

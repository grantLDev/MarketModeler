# Data provenance

Every file in this directory is **real recorded market data**. Market Modeler
generates no synthetic prices, and the backtest engine has no code path that
invents a quote.

## Why these sources and not the live APIs

The intended primary sources were the vendors' own public endpoints:

- `https://gamma-api.polymarket.com/markets?closed=true`
- `https://clob.polymarket.com/prices-history`
- `https://api.elections.kalshi.com/trade-api/v2/markets?status=settled`
- `.../candlesticks`

Both hosts are blocked by the egress policy of the environment this project
was built in (the proxy answers `403` to `CONNECT` for
`gamma-api.polymarket.com:443` and `api.elections.kalshi.com:443`). They are
free and unauthenticated for historical reads, so nothing but network policy
prevents their use.

The adapters in `app/ingest/live.py` speak to those endpoints directly and
are switched on by environment variable. When run somewhere with open
egress, they write into exactly the same canonical tables the vendored files
populate, so no downstream code changes. See the README's "Going live"
section.

Meanwhile, the datasets below were reachable and are genuinely historical,
so the app ships with real data rather than a mock.

## Files

| File | Rows | Source | License |
|---|---|---|---|
| `kalshi_markets_2022-05-17.csv` | 3,593 | [mickbransfield/kalshi](https://github.com/mickbransfield/kalshi) — dump of Kalshi's public markets API | MIT |
| `kalshi_markets_2022-06-30.csv` | 5,070 | same repo, 44 days later | MIT |
| `kalshi_tick_history.json` | 100 contracts, dense ticks | [lognorman20/kalshi-data](https://github.com/lognorman20/kalshi-data) | public repo |
| `kalshi_market_data.json` | 100 contract metadata blocks | same repo | public repo |
| `polymarket_markets.csv` | 9,550 | [manja316/polymarket-historical-data](https://github.com/manja316/polymarket-historical-data), collected from the Gamma API | CC-BY-4.0 |
| `polymarket_prices_15min.csv` | 100,000 | same repo, 15-minute CLOB snapshots | CC-BY-4.0 |

Attribution for the CC-BY-4.0 Polymarket dataset is retained here and in the
project README as that license requires.

## The settlement-contamination problem

This is the reason `is_pre_resolution` exists on every observation.

These datasets store a contract's settlement value in the same column as its
trading price. In `kalshi_markets_2022-06-30.csv`, contracts with
`status=finalized` have a mean `last_price` of **92c when the result was YES**
and **5.6c when it was NO**; 2,606 of 4,628 are pinned at exactly 0 or 100.
That column is the answer key, not a quote you could have traded.

Wiring it into a backtest as an entry price produces a ~100% win rate and a
model that is worth nothing. The normalizer therefore marks an observation
tradable only when the contract was still live when the snapshot was taken,
and `app/engine/backtest.py` refuses to open a position on any observation
where the flag is false.

## What that leaves

After normalization (`python -m app.ingest.normalize`):

- **14,635 contracts** across both venues, 12,101 with a known resolution
- **58,857 observations**, of which **50,097 are tradable** (pre-resolution)
- **1,986 contracts carry a usable price path** (>= 5 tradable observations,
  median 25) — this is the universe for horizon backtests, and it is large
- **150 contracts** pair a live quote with a later-recorded outcome — the
  lookahead-free universe for hold-to-resolution backtests, and it is small

That asymmetry is a property of snapshot data, not a bug. Cross-sectional
dumps capture most contracts *after* they settle. The engine surfaces the
small-sample problem as an explicit warning on resolution-mode runs rather
than hiding it, and the live Kalshi candlestick adapter is the documented
route to expanding it.

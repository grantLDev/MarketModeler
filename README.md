# Market Modeler

A no-code quantitative model builder for prediction markets. Assemble a
strategy from blocks, read back what it actually does in plain language,
backtest it against real Kalshi and Polymarket history, and get a report that
tells you honestly whether the result means anything.

The engine ships with **real historical data** — 14,635 contracts and 58,857
price observations across both venues. No synthetic prices are generated
anywhere in the codebase.

---

## Quick start

Two processes. Python 3.11+ and Node 20+.

```bash
# 1. Engine (FastAPI) — seeds the database on first boot
cd backend
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --port 8000

# 2. Web (Next.js), in a second terminal
cd frontend
npm install
npm run dev
```

Open <http://localhost:3000>. The terminal boots, prints the real dataset
counts it just loaded, and drops you into the builder with a working strategy
already assembled. Press **Run backtest**.

Tests: `cd backend && .venv/bin/python -m pytest` (24 tests — needs the
`[dev]` extra above).

---

## The one thing that matters most

Prediction-market datasets store a contract's **settlement value in the same
column as its trading price**. Once a market resolves, its last price is
pinned to ~0 or ~1 by the settlement itself.

In the shipped Kalshi snapshot, contracts with `status=finalized` have a mean
`last_price` of **92¢ when the result was YES** and **5.6¢ when it was NO**;
2,606 of 4,628 sit at exactly 0 or 100. That column is the answer key, not a
quote anyone could have traded.

Wire it into a backtest as an entry price and you get a ~100% win rate and a
model worth nothing. So:

- every observation carries `is_pre_resolution`, set at ingest time from
  whether the contract was still trading when the quote was captured;
- `app/engine/backtest.py` opens positions **only** on observations where that
  flag is true;
- a test (`test_settled_observations_never_become_entries`) builds exactly
  that trap and asserts the engine declines it.

This costs a lot of sample size — see "What the data supports" — and that
tradeoff is the right one. A small honest backtest beats a large dishonest one.

---

## Data source strategy

### What was intended

The primary sources were the vendors' own public endpoints, which are free and
need no auth for historical reads:

- `gamma-api.polymarket.com/markets?closed=true`
- `clob.polymarket.com/prices-history`
- `api.elections.kalshi.com/trade-api/v2/markets?status=settled`
- `.../candlesticks`

**Both hosts are blocked by the egress policy of the environment this was
built in** — the proxy returns `403` to `CONNECT` for
`gamma-api.polymarket.com:443` and `api.elections.kalshi.com:443`. Nothing but
network policy prevents their use.

Adapters for all four endpoints are written and live in
`backend/app/ingest/live.py`. They emit the same canonical rows the vendored
loaders do, so switching over changes no downstream code. They have **not**
been executed against the live hosts, for the reason above.

### What shipped instead

Real historical datasets published on GitHub, which was reachable. Full
provenance, row counts and licences: **`backend/data/raw/SOURCES.md`**.

| Venue | Source | What it gives |
|---|---|---|
| Kalshi | [mickbransfield/kalshi](https://github.com/mickbransfield/kalshi) — two dated dumps of the public markets API (2022-05-17, 2022-06-30) | 5,085 contracts with settlement results, lifecycle dates, volume, open interest |
| Kalshi | [lognorman20/kalshi-data](https://github.com/lognorman20/kalshi-data) | dense tick history for 46 contracts |
| Polymarket | [manja316/polymarket-historical-data](https://github.com/manja316/polymarket-historical-data) (CC-BY-4.0) | 9,550 contracts + 100,000 real 15-minute price snapshots |

Attribution for the CC-BY-4.0 Polymarket dataset is retained here and in
`SOURCES.md` as that licence requires.

Raw files are vendored under `backend/data/raw/`. `python -m app.ingest.normalize`
turns them into the canonical `contracts` / `observations` tables; the seeder
runs it automatically if the curated files are missing.

### What the data supports (and what it doesn't)

After normalization: **14,635 contracts**, **58,857 observations**, of which
**50,097 are tradable**, and **12,101 contracts have a known outcome**.

Those numbers do not combine the way you would hope:

- **1,986 contracts carry a usable price path** (≥5 tradable observations,
  median 25). This is the universe for **horizon** backtests, and it is
  healthy — ~48,000 lookahead-free decision points.
- **150 contracts pair a live quote with a later-recorded outcome.** This is
  the entire lookahead-free universe for **hold-to-resolution** backtests, and
  it is small.

That asymmetry is a property of snapshot data, not a bug: cross-sectional
dumps capture most contracts *after* they settle, and those quotes are
settlement-contaminated. Rather than hide it, the app surfaces it — a
resolution-mode run trips the small-sample safeguard immediately, which is the
correct response.

Kalshi's `/candlesticks` endpoint is the documented fix: it returns quotes
recorded *while a market was trading*, which would expand the resolution
universe by orders of magnitude. It is implemented and waiting on egress.

### Going live

Nothing is required to run the app. Historical reads on both venues are public
and unauthenticated; a Kalshi key only raises rate limits.

| Variable | Needed for | Where to get it |
|---|---|---|
| `MM_KALSHI_API_KEY_ID` | Higher Kalshi rate limits | kalshi.com → Account → API Keys |
| `MM_KALSHI_PRIVATE_KEY_PEM` | Signing Kalshi requests (RSA-PSS) | downloaded once when you create the key |
| `MM_DATABASE_URL` | Postgres instead of SQLite | e.g. `postgresql+psycopg://user:pass@host/market_modeler` |

With credentials set, `pip install cryptography` and run
`python -m app.ingest.live`. Without them the app uses the vendored real data,
which is the default and needs no configuration.

---

## Architecture

```
frontend/  Next.js 15 (App Router) + React 19 + TypeScript
   │       Rendering, the block builder, live run visualization, reports.
   │       No quant logic — it never computes a return.
   │
   │  REST + Server-Sent Events, proxied same-origin via next.config.mjs
   ▼
backend/   FastAPI + pandas/numpy
           Ingest, schema, block registry, strategy compiler, backtest
           engine, safeguards, explainer.
```

### Why these choices

**REST + SSE, with a hand-written typed client.** Eight endpoints, one of
which streams. A generated client or GraphQL would add a schema toolchain to
save maybe 200 lines of `lib/types.ts`. SSE (not WebSockets) because progress
is one-directional and SSE survives proxies without extra machinery. The
backtest is a POST carrying the strategy graph, so the client uses
`fetch` + `ReadableStream` rather than `EventSource`.

**SQLite by default, Postgres-ready.** The curated dataset is ~60k rows —
several orders of magnitude below where a server database earns its
operational cost, and it makes `git clone && run` work with no services. The
schema is plain SQLAlchemy Core with no SQLite-specific types, so moving to
Postgres is a URL change. Postgres becomes right once live ingestion runs
continuously and multiple users write concurrently.

**pandas in-process, cached.** Backtests are read-only over a dataset that
changes only on ingest, so the whole table is loaded into pandas once
(`app/db.py`) and reused. This turns a multi-second run into a sub-second one
and is why the run visualization needs playback pacing rather than throttling.

**The block registry is the single source of truth.** `app/blocks/registry.py`
defines every block's parameters, bounds, explanation and degrees-of-freedom
cost. The API serves it; the builder UI renders itself from it. Adding a block
makes it appear in the UI, with its explanation and validation, with no
frontend change — and the text a user reads can never drift from the code that
runs.

**Compilation is separate from execution.** `app/engine/compile.py` turns the
user's graph into a validated `StrategyPlan`. The pre-backtest explainer reads
*that same plan*, so the plain-language summary describes exactly what will
run.

### How a strategy executes

```
blocks → compile → universe filter → features → signals → combine → trades
                                                                      │
                        ┌─────────────────────────────────────────────┤
                        ▼                    ▼            ▼           ▼
                   walk-forward         IS/OOS split   baselines  safeguards
```

Features are backward-looking `groupby.shift`/`rolling` over a time-sorted
frame, so no value can encode information from after its own timestamp. Only
the **exit** looks forward — that is the outcome being measured, not an input
to the decision. `test_features_do_not_read_forward` asserts that changing a
later price leaves every earlier feature untouched.

P&L is computed the way these contracts actually pay: buying YES costs
`price`, buying NO costs `1 − price`, the fee is charged in probability points
against whichever side is bought, and settlement pays 1 or 0.

---

## Overfitting safeguards

A hard requirement, so they get their own module
(`app/engine/overfitting.py`) with thresholds as named constants and their
reasoning attached — a user should be able to see what standard they are held
to and disagree with it.

| Check | Fires when | Why |
|---|---|---|
| **Sample size** | < 30 trades (error), < 100 (warning) | Below ~30 the confidence interval on the win rate is wider than any edge being measured. The warning quotes the actual standard error. |
| **Over-parameterization** | trades ÷ tunable params < 25 | Every threshold is a chance to fit noise. Weighted combination counts each weight as a further degree of freedom. |
| **Concentration** | one category / period / venue > 60% of gross profit | The headline number would be describing that pocket, not the strategy. |
| **Contract concentration** | top 5% of winners > 80% of profit | A handful of lucky positions, not a repeatable process. |
| **Out-of-sample degradation** | OOS return ≤ 0, or ≥50% below in-sample | The signature of a model fitted to its own history. |
| **Walk-forward consistency** | < 60% of periods profitable | A durable edge shows up in most periods, not one lucky stretch. |
| **Baselines** | loses to always-YES, always-favourite, or random | If the blocks add nothing over a thoughtless rule, they add nothing. Baselines whose mean is carried by outliers (positive mean, negative median — a 2¢ longshot that settles YES returns +4900%) are flagged `skewed` and downgraded, because losing to two lottery tickets is a fact about the sample, not a verdict on the strategy. |
| **Repeat entries** | > 3 trades per contract | Repeat entries are correlated; the effective sample is the contract count. |

**Validation design.** The in/out-of-sample split is **chronological, never
random** — a random split lets later trades inform the earlier period, which
is the classic leak. Walk-forward cuts the timeline into consecutive blocks
and scores each independently. Baselines run on the *same* contracts over the
*same* period with the *same* costs, so any difference is attributable to
signal selection rather than a friendlier universe.

**Feasibility pre-flight** (`app/engine/feasibility.py`) is a separate concern
from overfitting: it catches signals that *cannot fire* on the selected data
and says why, instead of returning a silent zero-trade result. All three of
its checks come from real limits of the shipped data — Polymarket snapshots
carry no per-quote volume; no contract has both a price path and a recorded
outcome; the two venues' price data don't overlap in time.

**Traceability.** Every run persists its graph and result, and the report's
trade ledger names each contract, the price paid, and what it settled or
exited at. Every headline number traces back to those rows.

---

## Using it

**Blocks** compose in four stages, executed in that order:

- **Universe** — venue, category, time to resolution, volume/liquidity floor,
  price band.
- **Signal** — momentum, mean reversion, volume spike, favourite–longshot
  bias, cross-venue divergence. Each emits a score in [−1, 1].
- **Combine** — ALL / ANY / WEIGHTED.
- **Execution** — stake, exit rule (fixed horizon or hold to resolution),
  round-trip cost, max entries per contract.

**Before running**, the brief restates the model in prose: what it filters
for, what it is trying to capture, what has to be true for it to make money,
and what is worth knowing first. It updates as you edit.

**While running**, the universe funnel empties filter by filter, the trade
tape streams each position as it is constructed, and the equity curve draws
itself. Every frame is a real engine event. The engine finishes in well under
a second, so the client buffers events and replays them at a readable rate —
the data and its order are exactly what the engine produced; only the playback
is paced. Reduced-motion users skip to the report.

**Afterwards**, the report leads with the safeguard verdict, *then* the
returns — a great return with a failed hold-out is worse than a mediocre one
that survived, and the layout should say so before the numbers seduce anyone.
Suggestions are derived from that run's own breakdowns and cite the numbers
that motivated them.

The three bundled starting points are entry points, not claims — two of the
three lose money, which is the honest outcome and exactly what the report is
for.

---

## Phase 2 — deliberately not built

Out of scope for this build, noted here and in code comments:

- **Paper trading, live execution, and P&L tracking over time.** The data
  layer is built for it — `live.py` already speaks to both venues' real
  endpoints — but nothing in this build places or simulates a live order.
- **Model source-code export.** Strategies are stored as JSON graphs and could
  be emitted as a standalone Python script; the compiler is the natural place.
- **User accounts.** Single local user, no auth. Strategies and runs are
  stored without an owner column.
- **Cross-venue signals in earnest.** Implemented, but the shipped snapshots
  don't overlap in time, so it cannot produce meaningful trades until live
  ingestion supplies concurrent coverage.
- **Order-book depth and slippage modelling.** Costs are a flat round-trip
  charge. Real fills depend on book depth, which the free datasets don't
  carry.
- **Portfolio-level backtesting.** Every trade is sized independently; there
  is no shared capital constraint, position limit, or correlation handling.

---

## Known limitations

- Hold-to-resolution backtests draw on 150 contracts. Real, lookahead-free,
  and too small to conclude much — the safeguards say so on every run.
- Volume-spike needs per-quote volume, which only the Kalshi tick history has;
  it produces very few trades on the shipped data.
- Kalshi price data is from 2022–2024 and Polymarket's from a single 2026
  session, so cross-venue work is blocked until live ingestion.
- `live.py` is written against the vendors' published contracts but unverified
  against the live hosts, because they are blocked here.
- Sharpe is reported per-trade, not annualized: the datasets span horizons
  from 15 minutes to months, and an annualization factor would imply a
  precision the data doesn't support.

---

## Layout

```
backend/
  app/
    blocks/registry.py      block catalogue — single source of truth
    engine/
      compile.py            graph → validated StrategyPlan
      backtest.py           universe → features → signals → trades
      metrics.py            stats, walk-forward, IS/OOS split
      baselines.py          always-YES / always-favourite / random
      overfitting.py        the safeguards
      feasibility.py        "this signal cannot fire, and here's why"
      explain.py            pre-run prose, post-run suggestions
    ingest/
      normalize.py          raw vendor files → canonical schema
      live.py               Kalshi + Polymarket API adapters (env-gated)
      seed.py               canonical files → database
    api/routes.py           REST + SSE
  data/raw/SOURCES.md       provenance, licences, row counts
  tests/test_engine.py      23 tests, lookahead guards first
frontend/
  app/theme.css             the design system — every token lives here
  components/               Boot, Builder, Inspector, Brief, RunVisualizer, Report
  lib/api.ts                typed client + SSE reader
```

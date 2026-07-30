"""The block catalogue.

A strategy is a graph of blocks in three stages, executed in this order:

    UNIVERSE  ->  SIGNAL  ->  COMBINE  ->  EXECUTION

``UNIVERSE`` blocks narrow *which contracts* are eligible. They are pure row
filters over contract metadata and are always safe.

``SIGNAL`` blocks score *when to enter*. Each emits a score in [-1, 1] per
candidate decision point: positive means "buy YES", negative "buy NO",
zero "no opinion".

``COMBINE`` decides how several signals fold into one decision.

``EXECUTION`` sets position sizing, the exit rule, and costs.

This registry is the single source of truth. The API serves it to the
frontend so the builder UI renders itself from the same definitions the
engine executes -- adding a block here makes it appear in the UI with its
explanation, defaults and validation, with no frontend change.

The ``explanation`` and ``plain_language`` fields exist because the intended
user is quant-curious but not a coder: every block has to be able to say what
it does in a sentence, and the pre-backtest summary is assembled from the
``plain_language`` templates.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Stage = Literal["universe", "signal", "combine", "execution"]
ParamType = Literal["number", "int", "select", "multiselect", "boolean", "range"]


@dataclass
class Param:
    key: str
    label: str
    type: ParamType
    default: Any
    help: str = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: list[dict[str, Any]] = field(default_factory=list)
    unit: str | None = None


@dataclass
class BlockDef:
    id: str
    stage: Stage
    label: str
    summary: str
    explanation: str
    params: list[Param] = field(default_factory=list)
    plain_language: str = ""
    # Free parameters this block contributes, used by the over-parameterization
    # check in app/engine/overfitting.py. A block whose knobs are all fixed
    # costs nothing; each tunable threshold is one degree of freedom.
    degrees_of_freedom: int = 0
    requires: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["params"] = [asdict(p) if not isinstance(p, dict) else p for p in self.params]
        return payload


# --------------------------------------------------------------------------
# Universe blocks
# --------------------------------------------------------------------------

VENUE_OPTIONS = [
    {"value": "kalshi", "label": "Kalshi"},
    {"value": "polymarket", "label": "Polymarket"},
]

BLOCKS: list[BlockDef] = [
    BlockDef(
        id="universe.venue",
        stage="universe",
        label="Venue",
        summary="Restrict to one or both exchanges.",
        explanation=(
            "Kalshi is a CFTC-regulated US exchange quoting in whole cents; "
            "Polymarket is an on-chain venue quoting decimal probabilities. "
            "Their contracts differ in fee treatment and liquidity, so many "
            "strategies only make sense on one of them. Selecting both is what "
            "makes cross-venue comparison signals available."
        ),
        params=[
            Param(
                key="venues",
                label="Venues",
                type="multiselect",
                default=["kalshi", "polymarket"],
                options=VENUE_OPTIONS,
                help="Contracts from any selected venue are eligible.",
            )
        ],
        plain_language="trading on {venues}",
    ),
    BlockDef(
        id="universe.category",
        stage="universe",
        label="Category",
        summary="Keep only contracts in chosen subject categories.",
        explanation=(
            "Category is the strongest single driver of behaviour in prediction "
            "markets. Sports markets resolve in days and are priced by sharp "
            "bettors; political markets run for months and carry more noise. "
            "Mixing them in one backtest usually hides more than it reveals."
        ),
        params=[
            Param(
                key="categories",
                label="Categories",
                type="multiselect",
                default=[],
                help="Empty means every category is allowed.",
            )
        ],
        plain_language="in the {categories} categories",
        degrees_of_freedom=1,
    ),
    BlockDef(
        id="universe.time_to_resolution",
        stage="universe",
        label="Time to resolution",
        summary="Filter by how far the contract is from settling.",
        explanation=(
            "Distance to resolution governs how much new information can still "
            "arrive. Contracts inside a week behave almost like a coin settling; "
            "long-dated ones drift on sentiment. Edge is frequently concentrated "
            "in one band, and this is the block that isolates it."
        ),
        params=[
            Param(
                key="min_days",
                label="Minimum days out",
                type="number",
                default=0,
                min=0,
                max=720,
                step=1,
                unit="days",
            ),
            Param(
                key="max_days",
                label="Maximum days out",
                type="number",
                default=365,
                min=1,
                max=1460,
                step=1,
                unit="days",
            ),
        ],
        plain_language="that settle between {min_days} and {max_days} days after entry",
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="universe.liquidity",
        stage="universe",
        label="Volume & liquidity floor",
        summary="Ignore contracts too thin to trade.",
        explanation=(
            "Backtests love illiquid markets because their printed prices are "
            "stale and look mispriced. In reality you could not get filled at "
            "those prices. A volume floor is the cheapest defence against an "
            "edge that exists only on paper."
        ),
        params=[
            Param(
                key="min_volume",
                label="Minimum contract volume",
                type="number",
                default=100,
                min=0,
                max=1_000_000,
                step=50,
            ),
            Param(
                key="min_liquidity",
                label="Minimum resting liquidity",
                type="number",
                default=0,
                min=0,
                max=1_000_000,
                step=100,
            ),
        ],
        plain_language="with at least {min_volume} contracts of volume",
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="universe.price_band",
        stage="universe",
        label="Price band",
        summary="Only consider contracts inside a probability range.",
        explanation=(
            "Longshots (under ~10c) and near-certainties (over ~90c) have very "
            "different microstructure from the middle of the book. The favourite-"
            "longshot bias -- longshots being persistently overpriced -- lives at "
            "the low end, and fee drag dominates at the high end."
        ),
        params=[
            Param(
                key="min_price",
                label="Minimum YES price",
                type="number",
                default=0.05,
                min=0.0,
                max=1.0,
                step=0.01,
            ),
            Param(
                key="max_price",
                label="Maximum YES price",
                type="number",
                default=0.95,
                min=0.0,
                max=1.0,
                step=0.01,
            ),
        ],
        plain_language="priced between {min_price} and {max_price}",
        degrees_of_freedom=2,
    ),
    # ----------------------------------------------------------------------
    # Signal blocks
    # ----------------------------------------------------------------------
    BlockDef(
        id="signal.momentum",
        stage="signal",
        label="Momentum",
        summary="Follow contracts whose probability is already moving.",
        explanation=(
            "Compares the current price to its price N observations ago. If the "
            "move exceeds the threshold, the signal points the same way, on the "
            "theory that information arrives gradually and the market is still "
            "digesting it. Only data at or before the decision point is used."
        ),
        params=[
            Param(
                key="lookback",
                label="Lookback (observations)",
                type="int",
                default=4,
                min=1,
                max=48,
                step=1,
            ),
            Param(
                key="threshold",
                label="Minimum move",
                type="number",
                default=0.03,
                min=0.005,
                max=0.5,
                step=0.005,
                help="Absolute change in probability, e.g. 0.03 = 3 cents.",
            ),
        ],
        plain_language=(
            "buying contracts that have moved at least {threshold} over the last "
            "{lookback} observations, in the direction of the move"
        ),
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="signal.mean_reversion",
        stage="signal",
        label="Mean reversion",
        summary="Fade sharp moves away from a rolling average.",
        explanation=(
            "The mirror image of momentum: when price runs far from its own "
            "rolling mean, bet on the gap closing. Prediction markets often "
            "overshoot on headlines and retrace once the news is priced. Works "
            "best in liquid markets; in thin ones an apparent overshoot is "
            "usually just a stale quote."
        ),
        params=[
            Param(
                key="window",
                label="Averaging window",
                type="int",
                default=8,
                min=2,
                max=64,
                step=1,
            ),
            Param(
                key="deviation",
                label="Deviation to fade",
                type="number",
                default=0.04,
                min=0.005,
                max=0.5,
                step=0.005,
            ),
        ],
        plain_language=(
            "fading contracts that sit more than {deviation} away from their "
            "{window}-observation average"
        ),
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="signal.volume_spike",
        stage="signal",
        label="Volume spike",
        summary="Act when trading activity jumps.",
        explanation=(
            "A sudden jump in volume relative to the contract's own recent "
            "baseline usually means new information. This block does not pick a "
            "direction on its own -- it amplifies whatever the price move is "
            "saying, so it is most useful weighted alongside momentum."
        ),
        params=[
            Param(
                key="multiple",
                label="Volume multiple",
                type="number",
                default=2.0,
                min=1.1,
                max=20.0,
                step=0.1,
                help="How many times the recent average volume counts as a spike.",
            ),
            Param(
                key="window",
                label="Baseline window",
                type="int",
                default=8,
                min=2,
                max=64,
                step=1,
            ),
        ],
        plain_language=(
            "only acting when volume is at least {multiple}x its recent average"
        ),
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="signal.favorite_longshot",
        stage="signal",
        label="Favourite–longshot bias",
        summary="Systematically sell cheap longshots, buy expensive favourites.",
        explanation=(
            "The most durable documented bias in betting markets: contracts "
            "priced near zero resolve YES less often than their price implies, "
            "and heavy favourites resolve YES more often. This block bets against "
            "longshots below the lower cut and with favourites above the upper "
            "one. It is a structural bet, not a timing signal."
        ),
        params=[
            Param(
                key="longshot_max",
                label="Longshot ceiling",
                type="number",
                default=0.15,
                min=0.01,
                max=0.45,
                step=0.01,
            ),
            Param(
                key="favorite_min",
                label="Favourite floor",
                type="number",
                default=0.85,
                min=0.55,
                max=0.99,
                step=0.01,
            ),
        ],
        plain_language=(
            "selling longshots under {longshot_max} and backing favourites over "
            "{favorite_min}"
        ),
        degrees_of_freedom=2,
    ),
    BlockDef(
        id="signal.cross_venue",
        stage="signal",
        label="Cross-venue divergence",
        summary="Trade the gap when the two exchanges disagree.",
        explanation=(
            "Pairs contracts whose titles describe the same event on Kalshi and "
            "Polymarket, and trades the cheaper side when the quoted "
            "probabilities diverge by more than the threshold. Needs both venues "
            "in the universe. Title matching is fuzzy, so treat matches as "
            "candidates rather than certainties -- every pair used is listed in "
            "the run's trade ledger so you can audit them."
        ),
        params=[
            Param(
                key="min_divergence",
                label="Minimum divergence",
                type="number",
                default=0.05,
                min=0.01,
                max=0.5,
                step=0.01,
            ),
            Param(
                key="min_title_similarity",
                label="Title match strictness",
                type="number",
                default=0.7,
                min=0.4,
                max=1.0,
                step=0.05,
            ),
        ],
        plain_language=(
            "buying the cheaper venue whenever Kalshi and Polymarket disagree by "
            "more than {min_divergence}"
        ),
        degrees_of_freedom=2,
        requires=["universe.venue"],
    ),
    # ----------------------------------------------------------------------
    # Combination
    # ----------------------------------------------------------------------
    BlockDef(
        id="combine.logic",
        stage="combine",
        label="Signal combination",
        summary="How multiple signals resolve into one decision.",
        explanation=(
            "ALL demands every signal agree (fewer, higher-conviction trades). "
            "ANY fires if one does (more trades, more noise). WEIGHTED averages "
            "the scores and trades when the blend clears the threshold. Each "
            "weight you hand-tune is a degree of freedom, so weights are counted "
            "against your sample size in the overfitting check."
        ),
        params=[
            Param(
                key="mode",
                label="Mode",
                type="select",
                default="all",
                options=[
                    {"value": "all", "label": "ALL must agree"},
                    {"value": "any", "label": "ANY may fire"},
                    {"value": "weighted", "label": "WEIGHTED blend"},
                ],
            ),
            Param(
                key="threshold",
                label="Conviction threshold",
                type="number",
                default=0.5,
                min=0.0,
                max=1.0,
                step=0.05,
                help="Blended score required to trade. Only used in WEIGHTED mode.",
            ),
        ],
        plain_language="requiring {mode} of the signals to agree",
    ),
    # ----------------------------------------------------------------------
    # Execution
    # ----------------------------------------------------------------------
    BlockDef(
        id="execution.position",
        stage="execution",
        label="Position & exit",
        summary="Stake per trade, exit rule, and trading costs.",
        explanation=(
            "'Hold to resolution' settles at 0 or 1 and needs contracts whose "
            "outcome is known — the smaller universe. 'Fixed horizon' exits N "
            "observations later at the market price, which works on any contract "
            "with a price path. Costs matter: prediction-market edges are thin, "
            "and a 2c round-trip erases most of them."
        ),
        params=[
            Param(
                key="exit_rule",
                label="Exit rule",
                type="select",
                default="horizon",
                options=[
                    {"value": "horizon", "label": "Fixed horizon"},
                    {"value": "resolution", "label": "Hold to resolution"},
                ],
            ),
            Param(
                key="horizon",
                label="Horizon (observations)",
                type="int",
                default=4,
                min=1,
                max=48,
                step=1,
            ),
            Param(
                key="stake",
                label="Stake per trade",
                type="number",
                default=100,
                min=1,
                max=10000,
                step=10,
                unit="$",
            ),
            Param(
                key="fee_per_contract",
                label="Round-trip cost",
                type="number",
                default=0.01,
                min=0.0,
                max=0.1,
                step=0.005,
                help="Charged against entry price, in probability points.",
            ),
            Param(
                key="max_trades_per_contract",
                label="Max entries per contract",
                type="int",
                default=1,
                min=1,
                max=20,
                step=1,
                help=(
                    "Repeated entries on one contract are highly correlated and "
                    "inflate apparent sample size. Keeping this at 1 is safest."
                ),
            ),
        ],
        plain_language="staking ${stake} per position and exiting via {exit_rule}",
    ),
]

BLOCKS_BY_ID: dict[str, BlockDef] = {b.id: b for b in BLOCKS}


def catalogue() -> list[dict[str, Any]]:
    return [b.to_dict() for b in BLOCKS]


def default_params(block_id: str) -> dict[str, Any]:
    block = BLOCKS_BY_ID.get(block_id)
    if block is None:
        raise KeyError(f"unknown block: {block_id}")
    return {p.key: p.default for p in block.params}

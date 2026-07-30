"""Storage schema.

Three tables carry the historical record:

``contracts``
    One row per tradable contract on either venue. Venue-neutral: a Kalshi
    market ticker and a Polymarket condition id both land here, which is what
    makes cross-venue signals expressible.

``observations``
    The price/probability time series, one row per (contract, timestamp).
    Prices are stored as YES probabilities in [0, 1] regardless of venue --
    Kalshi quotes integer cents and Polymarket quotes decimals, and
    normalizing at write time means no signal code ever has to care.

``strategies`` / ``backtest_runs``
    User-built block graphs and their results, kept so a run stays traceable
    to the exact configuration that produced it.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Contract(Base):
    __tablename__ = "contracts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contract_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    venue: Mapped[str] = mapped_column(String(24), index=True)
    external_id: Mapped[str] = mapped_column(String(120), index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(80), index=True, default="Uncategorized")

    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    # "YES" / "NO" / None while unresolved. Nullable on purpose: an unresolved
    # contract is a legitimate row, not missing data.
    resolution: Mapped[str | None] = mapped_column(String(8), index=True)
    status: Mapped[str] = mapped_column(String(24), default="unknown")

    volume: Mapped[float | None] = mapped_column(Float)
    dollar_volume: Mapped[float | None] = mapped_column(Float)
    liquidity: Mapped[float | None] = mapped_column(Float)
    open_interest: Mapped[float | None] = mapped_column(Float)
    duration_days: Mapped[float | None] = mapped_column(Float)

    source_dataset: Mapped[str] = mapped_column(String(120), default="")

    observations: Mapped[list["Observation"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan"
    )

    __table_args__ = (Index("ix_contract_venue_category", "venue", "category"),)


class Observation(Base):
    __tablename__ = "observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contract_id: Mapped[int] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), index=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    yes_price: Mapped[float] = mapped_column(Float)
    yes_bid: Mapped[float | None] = mapped_column(Float)
    yes_ask: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    open_interest: Mapped[float | None] = mapped_column(Float)
    liquidity: Mapped[float | None] = mapped_column(Float)

    # True only when the quote was captured while the contract was still
    # trading. The engine will not open a position on a false row -- see
    # app/ingest/normalize.py for why this flag is load-bearing.
    is_pre_resolution: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    source_dataset: Mapped[str] = mapped_column(String(120), default="")

    contract: Mapped[Contract] = relationship(back_populates="observations")

    __table_args__ = (Index("ix_obs_contract_ts", "contract_id", "ts"),)


class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    # The block graph exactly as the builder produced it.
    graph: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id"))
    run_key: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")

    graph: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

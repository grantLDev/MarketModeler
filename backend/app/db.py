"""Engine/session wiring plus the in-process dataset cache.

Backtests are read-only over a dataset that changes only when someone runs
an ingest. Rather than round-tripping SQL for every run, the whole curated
table is loaded into pandas once and reused; at ~60k rows this is a few MB
and turns a multi-second run into a sub-second one.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import Base

_connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}

engine = create_engine(settings.database_url, future=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def init_db() -> None:
    Base.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


# --------------------------------------------------------------------------
# Dataset cache
# --------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict[str, pd.DataFrame] | None = None


def load_frames(refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Return ``{"contracts": df, "observations": df}`` straight from SQL."""
    global _cache
    with _cache_lock:
        if _cache is not None and not refresh:
            return _cache

        contracts = pd.read_sql_table("contracts", engine)
        observations = pd.read_sql_table("observations", engine)

        for frame, cols in (
            (contracts, ["created_at", "open_at", "close_at"]),
            (observations, ["ts"]),
        ):
            for col in cols:
                if col in frame:
                    frame[col] = pd.to_datetime(frame[col], utc=True, errors="coerce")

        if not observations.empty:
            observations["is_pre_resolution"] = observations["is_pre_resolution"].astype(bool)
            # Denormalize the few contract fields every signal needs so the
            # engine never has to merge mid-run.
            observations = observations.merge(
                contracts[["id", "contract_key", "venue", "category", "resolution", "close_at"]]
                .rename(columns={"id": "contract_id"}),
                on="contract_id",
                how="left",
            )
            observations = observations.sort_values(["contract_id", "ts"]).reset_index(drop=True)

        _cache = {"contracts": contracts, "observations": observations}
        return _cache


def invalidate_cache() -> None:
    global _cache
    with _cache_lock:
        _cache = None

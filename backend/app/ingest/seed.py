"""Load the curated dataset into the database.

Idempotent: running it twice leaves the same rows. Safe to call on startup.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
from sqlalchemy import delete, select

from app.config import settings
from app.db import SessionLocal, engine, init_db, invalidate_cache
from app.ingest import normalize
from app.models import Contract, Observation

log = logging.getLogger(__name__)


def _clean(value):
    """NaN/NaT -> None.

    ``DataFrame.where(notna, None)`` does not survive float columns -- pandas
    coerces the sentinel straight back to NaN -- so values are sanitized one
    at a time on the way into SQLAlchemy.
    """
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _curated_paths() -> tuple[Path, Path]:
    return (
        settings.curated_dir / "contracts.csv.gz",
        settings.curated_dir / "observations.csv.gz",
    )


def ensure_curated() -> None:
    """Build the curated CSVs from raw vendor files if they are absent."""
    contracts_path, observations_path = _curated_paths()
    if contracts_path.exists() and observations_path.exists():
        return
    log.info("curated dataset missing; building from raw sources")
    normalize.write(settings.curated_dir)


def seed(force: bool = False) -> dict[str, int]:
    """Populate ``contracts`` and ``observations`` from the curated CSVs."""
    init_db()
    ensure_curated()
    contracts_path, observations_path = _curated_paths()

    with SessionLocal() as session:
        existing = session.scalar(select(Contract).limit(1))
        if existing is not None and not force:
            counts = _counts()
            log.info("database already seeded (%s contracts)", counts["contracts"])
            return counts

        if force:
            session.execute(delete(Observation))
            session.execute(delete(Contract))
            session.commit()

    contracts = pd.read_csv(contracts_path)
    observations = pd.read_csv(observations_path)

    # format="ISO8601" is required, not cosmetic: sources mix second- and
    # microsecond-precision stamps, and pandas otherwise locks onto the
    # format of the first row and coerces every other row to NaT.
    for col in ("created_at", "open_at", "close_at"):
        contracts[col] = pd.to_datetime(
            contracts[col], utc=True, errors="coerce", format="ISO8601"
        )
    observations["ts"] = pd.to_datetime(
        observations["ts"], utc=True, errors="coerce", format="ISO8601"
    )
    observations = observations.dropna(subset=["ts", "yes_price"])

    with SessionLocal() as session:
        session.bulk_insert_mappings(
            Contract,
            [
                {
                    "contract_key": row["contract_key"],
                    "venue": row["venue"],
                    "external_id": str(row["external_id"]),
                    "title": _clean(row["title"]) or "",
                    "category": _clean(row["category"]) or "Uncategorized",
                    "created_at": _clean(row["created_at"]),
                    "open_at": _clean(row["open_at"]),
                    "close_at": _clean(row["close_at"]),
                    "resolution": _clean(row["resolution"]),
                    "status": _clean(row["status"]) or "unknown",
                    "volume": _clean(row["volume"]),
                    "dollar_volume": _clean(row["dollar_volume"]),
                    "liquidity": _clean(row["liquidity"]),
                    "open_interest": _clean(row["open_interest"]),
                    "duration_days": _clean(row["duration_days"]),
                    "source_dataset": _clean(row["source_dataset"]) or "",
                }
                for row in contracts.to_dict("records")
            ],
        )
        session.commit()

        id_by_key = dict(session.execute(select(Contract.contract_key, Contract.id)).all())

    observations["contract_id"] = observations["contract_key"].map(id_by_key)
    observations = observations.dropna(subset=["contract_id"])

    with SessionLocal() as session:
        session.bulk_insert_mappings(
            Observation,
            [
                {
                    "contract_id": int(row["contract_id"]),
                    "ts": row["ts"],
                    "yes_price": float(row["yes_price"]),
                    "yes_bid": _clean(row["yes_bid"]),
                    "yes_ask": _clean(row["yes_ask"]),
                    "volume": _clean(row["volume"]),
                    "open_interest": _clean(row["open_interest"]),
                    "liquidity": _clean(row["liquidity"]),
                    "is_pre_resolution": bool(row["is_pre_resolution"]),
                    "source_dataset": _clean(row["source_dataset"]) or "",
                }
                for row in observations.to_dict("records")
            ],
        )
        session.commit()

    invalidate_cache()
    return _counts()


def _counts() -> dict[str, int]:
    with SessionLocal() as session:
        return {
            "contracts": session.query(Contract).count(),
            "observations": session.query(Observation).count(),
        }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for name, count in seed(force=True).items():
        print(f"{name:>16}: {count:,}")

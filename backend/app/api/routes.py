"""HTTP surface.

REST rather than GraphQL or an RPC layer: there are ~8 endpoints, one of
which needs to stream, and REST + SSE is the lowest-ceremony way to get a
typed client and a progress stream without adding a schema toolchain. The
TypeScript client in ``frontend/lib/api.ts`` mirrors these by hand.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from queue import Empty, Queue
from threading import Thread
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.blocks.registry import catalogue
from app.db import SessionLocal, load_frames
from app.engine import explain
from app.engine.backtest import build_candidates, run_backtest
from app.engine.compile import CompileError, compile_graph
from app.engine.overfitting import health_score
from app.models import BacktestRun, Strategy
from app.schemas import BacktestRequest, StrategyCreate, StrategyGraph

log = logging.getLogger(__name__)
router = APIRouter()


def _compile_or_400(graph: dict[str, Any]):
    try:
        return compile_graph(graph)
    except CompileError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# --------------------------------------------------------------------------
# Catalogue and dataset
# --------------------------------------------------------------------------


@router.get("/blocks")
def get_blocks() -> dict[str, Any]:
    """The block catalogue. The builder UI renders itself from this."""
    return {"blocks": catalogue()}


@router.get("/dataset")
def get_dataset() -> dict[str, Any]:
    frames = load_frames()
    contracts, observations = frames["contracts"], frames["observations"]

    if contracts.empty:
        raise HTTPException(status_code=503, detail="Dataset is empty — run the seed step.")

    categories = (
        contracts.groupby(["venue", "category"])
        .size()
        .reset_index(name="contracts")
        .sort_values("contracts", ascending=False)
    )

    tradable = observations[observations["is_pre_resolution"]] if not observations.empty else observations

    return {
        "contracts": int(len(contracts)),
        "observations": int(len(observations)),
        "tradable_observations": int(len(tradable)),
        "resolved_contracts": int(contracts["resolution"].notna().sum()),
        "venues": contracts["venue"].value_counts().to_dict(),
        "categories": categories.to_dict("records"),
        "date_range": {
            "start": tradable["ts"].min().isoformat() if not tradable.empty else None,
            "end": tradable["ts"].max().isoformat() if not tradable.empty else None,
        },
        "contracts_with_paths": (
            int((tradable.groupby("contract_id").size() >= 5).sum())
            if not tradable.empty
            else 0
        ),
        "sources": (
            contracts.groupby("source_dataset").size().reset_index(name="contracts").to_dict("records")
        ),
    }


# --------------------------------------------------------------------------
# Explain
# --------------------------------------------------------------------------


@router.post("/explain")
def post_explain(graph: StrategyGraph) -> dict[str, Any]:
    """Pre-backtest breakdown: what this model is looking for, in prose."""
    plan = _compile_or_400(graph.model_dump())

    candidates, funnel = build_candidates(plan)
    if isinstance(candidates, pd.DataFrame) and not candidates.empty:
        resolved = candidates[candidates["resolution"].isin(["YES", "NO"])]
        stats = {
            "eligible_contracts": int(candidates["contract_id"].nunique()),
            "eligible_observations": int(len(candidates)),
            "resolved_contracts": int(resolved["contract_id"].nunique()),
            "venues": candidates["venue"].value_counts().to_dict(),
            "top_categories": (
                candidates.groupby("category")["contract_id"]
                .nunique()
                .sort_values(ascending=False)
                .head(6)
                .to_dict()
            ),
            "median_days_to_resolution": (
                float(candidates["days_to_resolution"].median())
                if candidates["days_to_resolution"].notna().any()
                else None
            ),
        }
    else:
        stats = {"eligible_contracts": 0, "eligible_observations": 0}

    return {
        "explanation": explain.describe_plan(plan, stats),
        "universe_preview": {"funnel": funnel, "stats": stats},
    }


# --------------------------------------------------------------------------
# Backtest
# --------------------------------------------------------------------------


def _execute(request: BacktestRequest) -> dict[str, Any]:
    plan = _compile_or_400(request.graph.model_dump())
    result = run_backtest(
        plan,
        in_sample_fraction=request.in_sample_fraction,
        folds=request.folds,
    )
    payload = result.to_dict()
    payload["health"] = health_score(result.summary.get("warnings", []))
    payload["suggestions"] = explain.suggest(plan, result.trades, result.summary)
    payload["explanation"] = explain.describe_plan(plan)
    return payload


@router.post("/backtest")
def post_backtest(request: BacktestRequest) -> dict[str, Any]:
    payload = _execute(request)
    _persist_run(request.graph.model_dump(), payload)
    return payload


@router.post("/backtest/stream")
def post_backtest_stream(request: BacktestRequest) -> StreamingResponse:
    """Server-sent events so the UI can visualize the run as it happens.

    The engine runs on a worker thread and pushes progress events into a
    queue; this generator drains it. pandas releases the GIL for the heavy
    numeric work, so the stream stays responsive.
    """
    plan = _compile_or_400(request.graph.model_dump())
    events: Queue = Queue()

    def worker() -> None:
        try:
            result = run_backtest(
                plan,
                progress=events.put,
                in_sample_fraction=request.in_sample_fraction,
                folds=request.folds,
            )
            payload = result.to_dict()
            payload["health"] = health_score(result.summary.get("warnings", []))
            payload["suggestions"] = explain.suggest(plan, result.trades, result.summary)
            payload["explanation"] = explain.describe_plan(plan)
            _persist_run(request.graph.model_dump(), payload)
            events.put({"stage": "result", "payload": payload})
        except Exception as exc:  # surfaced to the client, not swallowed
            log.exception("backtest failed")
            events.put({"stage": "error", "message": str(exc)})
        finally:
            events.put({"stage": "__end__"})

    thread = Thread(target=worker, daemon=True)
    thread.start()

    def stream():
        while True:
            try:
                event = events.get(timeout=60)
            except Empty:
                yield ": keep-alive\n\n"
                continue
            if event.get("stage") == "__end__":
                break
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _persist_run(graph: dict[str, Any], payload: dict[str, Any]) -> None:
    """Keep every run so a result stays traceable to the graph that made it."""
    try:
        with SessionLocal() as session:
            session.add(
                BacktestRun(
                    run_key=uuid.uuid4().hex[:16],
                    status="complete",
                    graph=graph,
                    result={
                        "summary": payload.get("summary"),
                        "health": payload.get("health"),
                        "trade_count": payload.get("trade_count"),
                    },
                    completed_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
    except Exception:
        log.warning("could not persist backtest run", exc_info=True)


@router.get("/runs")
def list_runs(limit: int = 20) -> dict[str, Any]:
    with SessionLocal() as session:
        rows = session.scalars(
            select(BacktestRun).order_by(BacktestRun.created_at.desc()).limit(limit)
        ).all()
        return {
            "runs": [
                {
                    "run_key": row.run_key,
                    "name": (row.graph or {}).get("name"),
                    "created_at": row.created_at.isoformat(),
                    "trade_count": (row.result or {}).get("trade_count"),
                    "health": (row.result or {}).get("health"),
                }
                for row in rows
            ]
        }


# --------------------------------------------------------------------------
# Saved strategies
# --------------------------------------------------------------------------


@router.get("/strategies")
def list_strategies() -> dict[str, Any]:
    with SessionLocal() as session:
        rows = session.scalars(select(Strategy).order_by(Strategy.updated_at.desc())).all()
        return {
            "strategies": [
                {
                    "id": row.id,
                    "name": row.name,
                    "description": row.description,
                    "graph": row.graph,
                    "created_at": row.created_at.isoformat(),
                    "updated_at": row.updated_at.isoformat(),
                }
                for row in rows
            ]
        }


@router.post("/strategies")
def create_strategy(payload: StrategyCreate) -> dict[str, Any]:
    _compile_or_400(payload.graph.model_dump())
    with SessionLocal() as session:
        row = Strategy(
            name=payload.name,
            description=payload.description,
            graph=payload.graph.model_dump(),
        )
        session.add(row)
        session.commit()
        return {"id": row.id, "name": row.name}


@router.delete("/strategies/{strategy_id}")
def delete_strategy(strategy_id: int) -> dict[str, bool]:
    with SessionLocal() as session:
        row = session.get(Strategy, strategy_id)
        if row is None:
            raise HTTPException(status_code=404, detail="strategy not found")
        session.delete(row)
        session.commit()
    return {"deleted": True}

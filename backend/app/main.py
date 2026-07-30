"""FastAPI application entry point."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.config import settings
from app.db import init_db, load_frames
from app.ingest.seed import seed

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("market_modeler")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Seed on boot so a fresh clone is demoable with one command."""
    init_db()
    counts = seed()
    log.info(
        "dataset ready: %s contracts, %s observations",
        f"{counts['contracts']:,}",
        f"{counts['observations']:,}",
    )
    load_frames(refresh=True)
    yield


app = FastAPI(
    title="Market Modeler Engine",
    version="0.1.0",
    description=(
        "Quant engine for the Market Modeler no-code prediction-market model builder."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "live_credentials": "configured" if settings.live_enabled else "absent"}

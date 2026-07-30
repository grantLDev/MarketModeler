"""Request/response models.

These are the contract the TypeScript client mirrors. Kept deliberately
loose on the analytics payloads (``dict[str, Any]``) because the summary
shape is driven by which breakdowns the data supports; the frontend types
describe them precisely on its own side.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class BlockInstanceIn(BaseModel):
    uid: str | None = None
    block_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    weight: float = 1.0
    enabled: bool = True


class StrategyGraph(BaseModel):
    name: str = "Untitled strategy"
    description: str = ""
    blocks: list[BlockInstanceIn] = Field(default_factory=list)


class BacktestRequest(BaseModel):
    graph: StrategyGraph
    in_sample_fraction: float = Field(default=0.6, ge=0.2, le=0.9)
    folds: int = Field(default=5, ge=2, le=12)


class StrategyCreate(BaseModel):
    name: str
    description: str = ""
    graph: StrategyGraph


class StrategyOut(BaseModel):
    id: int
    name: str
    description: str
    graph: dict[str, Any]
    created_at: str
    updated_at: str


class ExplainResponse(BaseModel):
    explanation: dict[str, Any]
    universe_preview: dict[str, Any]


class DatasetStats(BaseModel):
    contracts: int
    observations: int
    tradable_observations: int
    resolved_contracts: int
    venues: dict[str, int]
    categories: list[dict[str, Any]]
    date_range: dict[str, str | None]
    sources: list[dict[str, Any]]

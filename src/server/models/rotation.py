"""Request and response models for the rotation API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class RotationRunIn(BaseModel):
    current_symbols: list[str] = Field(default_factory=list)
    as_of: str
    snapshots: list[dict[str, Any]] = Field(default_factory=list)
    bars_by_code: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    #: Optional universe scope; with no bars_by_code this is refused (422).
    symbols: list[str] | None = None
    #: Conservative default drops the as_of day's bar (not yet closed at as_of).
    closed_bars_only: bool = True


class RotationItemOut(BaseModel):
    id: str | None = None
    run_id: str | None = None
    code: str
    rank: int | None = None
    score: float | None = None
    factors: dict[str, Any] = Field(default_factory=dict)
    action: str
    reason: str = ""


class RotationRunOut(BaseModel):
    id: str
    trigger: str
    config: dict[str, Any] = Field(default_factory=dict)
    universe_count: int
    ranked_count: int
    status: str
    error: str | None = None
    created_at: datetime


class RotationRunDetailOut(RotationRunOut):
    items: list[RotationItemOut] = Field(default_factory=list)


class RotationRunListOut(BaseModel):
    runs: list[RotationRunOut] = Field(default_factory=list)


class RotationCompareIn(BaseModel):
    """Inputs for an inline "execute rotation vs hold" comparison."""

    initial_holdings: dict[str, float] = Field(default_factory=dict)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    prices_start: dict[str, float] = Field(default_factory=dict)
    prices_end: dict[str, float] = Field(default_factory=dict)
    cash_start: float = 0.0
    #: Per-position cash number, or {code: weight of initial equity}; null splits equally.
    budget: float | dict[str, float] | None = None
    cost_bps: float | None = None
    lot_sizes: dict[str, int] | None = None
    multipliers: dict[str, float] | None = None

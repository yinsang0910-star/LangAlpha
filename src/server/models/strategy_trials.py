"""Request and response models for the strategy trial validation API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field


class TrialCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    template: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbols: list[str] = Field(min_length=1)
    start_date: date
    end_date: date
    initial_capital: float = Field(default=100_000.0, gt=0)
    fee_config: dict[str, Any] = Field(default_factory=dict)
    slippage_bps: float = Field(default=0.0, ge=0)
    impact_bps: float = Field(default=0.0, ge=0)
    benchmark: str | None = Field(default=None, max_length=64)


class TrialRunOut(BaseModel):
    id: str
    trial_id: str
    run_no: int
    status: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    layers: dict[str, Any] = Field(default_factory=dict)
    verdict: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class TrialOut(BaseModel):
    id: str
    name: str
    template: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbols: list[str] = Field(default_factory=list)
    start_date: date
    end_date: date
    initial_capital: float
    fee_config: dict[str, Any] = Field(default_factory=dict)
    slippage_bps: float
    impact_bps: float
    benchmark: str | None = None
    state: str
    family_id: str | None = None
    created_at: datetime
    updated_at: datetime


class TrialDetailOut(TrialOut):
    runs: list[TrialRunOut] = Field(default_factory=list)


class TrialListOut(BaseModel):
    trials: list[TrialOut] = Field(default_factory=list)

"""Request and response models for the paper trial ledger API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class PaperTrialCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    template: str = Field(min_length=1, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)
    symbols: list[str] = Field(min_length=1)
    account_id: str | None = None
    strategy_trial_id: str | None = None


class PaperPositionOpenIn(BaseModel):
    symbol: str = Field(min_length=1)
    market: str = Field(min_length=1)
    side: str = "long"
    qty: float = Field(gt=0)
    entry_price: float = Field(gt=0)
    entry_time: datetime | None = None
    stop_price: float | None = Field(default=None, gt=0)
    new_risk: float | None = Field(default=None, ge=0)
    fees: float = Field(ge=0)
    fee_source: str = Field(min_length=1)
    multiplier: float | None = Field(default=None, gt=0)


class PaperPositionCloseIn(BaseModel):
    qty: float | None = Field(default=None, gt=0)
    position_id: str
    exit_price: float = Field(gt=0)
    exit_time: datetime | None = None
    fees: float = Field(default=0.0, ge=0)
    fee_source: str | None = None
    note: str = ""


class PaperTrialStateIn(BaseModel):
    state: str


class PaperPositionOut(BaseModel):
    multiplier: float | None = None
    id: str
    paper_trial_id: str
    symbol: str
    market: str
    side: str
    qty: float
    entry_price: float
    entry_time: datetime
    stop_price: float | None = None
    new_risk: float | None = None
    status: str
    exit_price: float | None = None
    exit_time: datetime | None = None
    fees: float = 0.0
    fee_source: str | None = None
    net_return: float | None = None
    updated_at: datetime


class PaperTradeOut(BaseModel):
    multiplier: float | None = None
    id: str
    paper_trial_id: str
    symbol: str
    market: str
    side: str
    qty: float
    entry_price: float
    exit_price: float
    entry_time: datetime
    exit_time: datetime
    fees: float
    fee_source: str | None = None
    net_return: float
    holding_days: float
    note: str = ""


class PaperSummaryOut(BaseModel):
    closed_count: int
    win_rate: float
    mean_net_return: float
    total_return: float
    max_drawdown: float
    expectancy: float | None
    return_basis: str
    groups: list[dict[str, Any]]
    open_count: int


class PaperTrialOut(BaseModel):
    id: str
    name: str
    template: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbols: list[str] = Field(default_factory=list)
    account_id: str | None = None
    strategy_trial_id: str | None = None
    state: str
    started_at: datetime
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PaperTrialDetailOut(PaperTrialOut):
    positions: list[PaperPositionOut] = Field(default_factory=list)
    trades: list[PaperTradeOut] = Field(default_factory=list)
    summary: PaperSummaryOut


class PaperTrialListOut(BaseModel):
    trials: list[PaperTrialOut] = Field(default_factory=list)

"""Request and response models for the autopilot API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AutopilotConfigOut(BaseModel):
    enabled: bool
    trd_env: str
    account_id: str
    symbols: list[str] = Field(default_factory=list)
    total_capital: float
    lot_size: dict[str, int] = Field(default_factory=dict)
    order_type: str
    days: int
    risk: dict[str, float] | None = None
    rotation_config: dict[str, Any] | None = None
    allocation_config: dict[str, Any] | None = None
    holdings: dict[str, float] = Field(default_factory=dict)
    paper_trial_id: str | None = None


class AutopilotRunOut(BaseModel):
    id: str
    trigger: str
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    summary: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class AutopilotRunListOut(BaseModel):
    runs: list[AutopilotRunOut] = Field(default_factory=list)


class AutopilotOrderOut(BaseModel):
    id: str
    run_id: str | None = None
    symbol: str
    market: str
    side: str
    qty: float
    dealt_qty: float = 0
    price: float | None = None
    order_type: str
    trd_env: str
    account_id: str
    action: str
    state: str
    policy_verdict: dict[str, Any] = Field(default_factory=dict)
    futu_order_id: str | None = None
    error: str | None = None
    idempotency_key: str
    paper_recorded_at: datetime | None = None
    paper_skipped_at: datetime | None = None
    paper_trial_id: str | None = None
    filled_at: datetime | None = None
    reconciled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None = None
    submitted_at: datetime | None = None


class AutopilotOrderListOut(BaseModel):
    orders: list[AutopilotOrderOut] = Field(default_factory=list)

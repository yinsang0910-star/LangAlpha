"""Request and response models for the broker account ledger API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AccountOut(BaseModel):
    acc_id: int
    trd_env: str
    acc_type: str | None = None
    markets: list[str] = []
    sim_acc_type: str | None = None
    raw: dict[str, Any] = {}
    first_seen: datetime
    last_seen: datetime


class AccountListOut(BaseModel):
    accounts: list[AccountOut]


class SnapshotOut(BaseModel):
    snapshot_id: int
    run_id: int | None = None
    acc_id: int
    trd_env: str
    observed_at: datetime
    cash: float | None = None
    total_assets: float | None = None
    market_val: float | None = None
    currency: str | None = None
    raw: dict[str, Any] = {}


class PositionOut(BaseModel):
    position_id: int
    snapshot_id: int
    acc_id: int
    trd_env: str
    code: str
    qty: float
    can_sell_qty: float | None = None
    cost_price: float | None = None
    market_val: float | None = None
    nominal_price: float | None = None
    currency: str | None = None
    as_of: datetime
    raw: dict[str, Any] = {}


class PositionListOut(BaseModel):
    snapshot_id: int
    positions: list[PositionOut]


class OrderOut(BaseModel):
    acc_id: int
    trd_env: str
    order_id: str
    code: str | None = None
    side: str | None = None
    order_type: str | None = None
    qty: float | None = None
    price: float | None = None
    status: str | None = None
    filled_qty: float | None = None
    avg_price: float | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    remark: str | None = None
    idempotency_key: str | None = None
    raw: dict[str, Any] = {}
    last_seen_at: datetime | None = None


class OrderListOut(BaseModel):
    orders: list[OrderOut]


class SyncRunOut(BaseModel):
    run_id: int
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    accounts: list[Any] = []
    counts: dict[str, Any] = {}
    errors: list[Any] = []


class SyncRunListOut(BaseModel):
    runs: list[SyncRunOut]


class FindingOut(BaseModel):
    finding_id: int
    run_id: int
    acc_id: int
    trd_env: str
    kind: str
    severity: str
    detail: dict[str, Any] = {}
    created_at: datetime


class FindingListOut(BaseModel):
    findings: list[FindingOut]


class SyncResultOut(BaseModel):
    run_id: int
    status: str
    counts: dict[str, Any] = {}
    errors: list[Any] = []
    accounts: list[Any] = []

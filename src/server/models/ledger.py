"""Request and response models for the broker account ledger API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, field_serializer


class LedgerRow(BaseModel):
    acc_id: int

    @field_serializer("raw", "detail", check_fields=False)
    def serialize_raw(self, row):
        return _account_ids(row)

    @field_serializer("acc_id")
    def serialize_account(self, value: int) -> str:
        return str(value)


def _account_ids(row):
    if isinstance(row, dict):
        return {
            key: str(value)
            if key in ("acc_id", "account_id") and value is not None
            else value
            for key, value in row.items()
        }
    return row


class SyncRows(BaseModel):
    accounts: list[Any] = []
    errors: list[Any] = []

    @field_serializer("accounts", "errors")
    def serialize_ids(self, rows):
        return [_account_ids(row) for row in rows]


class AccountOut(LedgerRow):
    trd_env: str
    acc_type: str | None = None
    markets: list[str] = []
    sim_acc_type: str | None = None
    raw: dict[str, Any] = {}
    first_seen: datetime
    last_seen: datetime


class AccountListOut(BaseModel):
    accounts: list[AccountOut]


class SnapshotOut(LedgerRow):
    snapshot_id: int
    run_id: int | None = None
    trd_env: str
    observed_at: datetime
    cash: float | None = None
    total_assets: float | None = None
    market_val: float | None = None
    currency: str | None = None
    raw: dict[str, Any] = {}


class PositionOut(LedgerRow):
    position_id: int
    snapshot_id: int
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


class OrderOut(LedgerRow):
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


class SyncRunOut(SyncRows):
    run_id: int
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    counts: dict[str, Any] = {}


class SyncRunListOut(BaseModel):
    runs: list[SyncRunOut]


class FindingOut(LedgerRow):
    finding_id: int
    run_id: int
    trd_env: str
    kind: str
    severity: str
    detail: dict[str, Any] = {}
    created_at: datetime


class FindingListOut(BaseModel):
    findings: list[FindingOut]


class SyncResultOut(SyncRows):
    run_id: int
    status: str
    counts: dict[str, Any] = {}

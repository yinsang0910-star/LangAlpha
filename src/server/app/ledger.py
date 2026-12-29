"""Broker account ledger API (/api/v1/ledger).

Reads what the sync service stored -- accounts, the latest snapshot and its
positions, orders, sync-run history and reconciliation findings -- and lets a
caller trigger one sync pass. Findings are records only: nothing here blocks,
changes or places an order.

- GET  /api/v1/ledger/accounts
- GET  /api/v1/ledger/accounts/{acc_id}/snapshot
- GET  /api/v1/ledger/accounts/{acc_id}/positions
- GET  /api/v1/ledger/accounts/{acc_id}/orders
- GET  /api/v1/ledger/sync-runs
- GET  /api/v1/ledger/findings
- POST /api/v1/ledger/sync
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from src.server.models.ledger import (
    AccountListOut,
    AccountOut,
    FindingListOut,
    FindingOut,
    OrderListOut,
    OrderOut,
    PositionListOut,
    PositionOut,
    SnapshotOut,
    SyncResultOut,
    SyncRunListOut,
    SyncRunOut,
)
from src.server.services import ledger as service
from src.server.utils.api import CurrentUserId, handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ledger", tags=["Ledger"])


@router.get("/accounts", response_model=AccountListOut)
@handle_api_exceptions("list ledger accounts", logger)
async def list_accounts(user_id: CurrentUserId) -> AccountListOut:
    """Every account recorded by a sync (REAL and SIMULATE alike)."""
    rows = await service.list_accounts()
    return AccountListOut(accounts=[AccountOut.model_validate(r) for r in rows])


@router.get("/accounts/{acc_id}/snapshot", response_model=SnapshotOut)
@handle_api_exceptions("read ledger snapshot", logger)
async def latest_snapshot(
    acc_id: int, user_id: CurrentUserId, trd_env: str | None = None
) -> SnapshotOut:
    """The account's latest funds snapshot."""
    row = await service.latest_snapshot(acc_id, trd_env)
    if row is None:
        raise HTTPException(status_code=404, detail="No snapshot for account")
    return SnapshotOut.model_validate(row)


@router.get("/accounts/{acc_id}/positions", response_model=PositionListOut)
@handle_api_exceptions("read ledger positions", logger)
async def latest_positions(
    acc_id: int, user_id: CurrentUserId, trd_env: str | None = None
) -> PositionListOut:
    """Positions recorded in the account's latest snapshot."""
    snapshot_id, rows = await service.latest_positions(acc_id, trd_env)
    if snapshot_id is None:
        raise HTTPException(status_code=404, detail="No snapshot for account")
    return PositionListOut(
        snapshot_id=snapshot_id,
        positions=[PositionOut.model_validate(r) for r in rows],
    )


@router.get("/accounts/{acc_id}/orders", response_model=OrderListOut)
@handle_api_exceptions("list ledger orders", logger)
async def list_orders(
    acc_id: int,
    user_id: CurrentUserId,
    trd_env: str | None = None,
    limit: int = 200,
) -> OrderListOut:
    """Orders seen for the account, most recently updated first."""
    rows = await service.list_orders(acc_id, trd_env, max(1, min(limit, 1000)))
    return OrderListOut(orders=[OrderOut.model_validate(r) for r in rows])


@router.get("/sync-runs", response_model=SyncRunListOut)
@handle_api_exceptions("list ledger sync runs", logger)
async def list_sync_runs(user_id: CurrentUserId, limit: int = 20) -> SyncRunListOut:
    """Recent sync passes, newest first."""
    rows = await service.list_sync_runs(max(1, min(limit, 200)))
    return SyncRunListOut(runs=[SyncRunOut.model_validate(r) for r in rows])


@router.get("/findings", response_model=FindingListOut)
@handle_api_exceptions("list reconciliation findings", logger)
async def list_findings(
    user_id: CurrentUserId,
    run_id: int | None = None,
    acc_id: int | None = None,
    trd_env: str | None = None,
    kind: str | None = None,
    severity: str | None = None,
    limit: int = 100,
) -> FindingListOut:
    """Reconciliation findings, newest first; filters are optional."""
    rows = await service.list_findings(
        run_id=run_id,
        acc_id=acc_id,
        trd_env=trd_env,
        kind=kind,
        severity=severity,
        limit=max(1, min(limit, 500)),
    )
    return FindingListOut(findings=[FindingOut.model_validate(r) for r in rows])


@router.post("/sync", response_model=SyncResultOut)
@handle_api_exceptions("sync broker ledger", logger)
async def sync_ledger(user_id: CurrentUserId) -> SyncResultOut:
    """Run one sync pass against OpenD through the adapter and store the result."""
    result = await service.sync_ledger()
    return SyncResultOut.model_validate(result)

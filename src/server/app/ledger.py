"""Broker account ledger API (/api/v1/ledger).

Reads what the sync service stored -- accounts, the latest snapshot and its
positions, orders, sync-run history and reconciliation findings -- and lets the
owner trigger one sync pass. Every read and write is scoped to the caller's
user id (the owner); another owner's account answers 403. Only a person's
session may trigger a sync; agent and service tokens are refused. Findings are
records only: nothing here blocks, changes or places an order.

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
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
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
from src.server.services.ledger import LedgerForbidden, SyncInProgress
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ledger", tags=["Ledger"])


async def require_owner(principal: CurrentPrincipal) -> Principal:
    """Only the account owner's session may trigger a sync."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the account owner may trigger a ledger sync",
                "type": "forbidden_for_token",
            },
        )
    return principal


Owner = Annotated[Principal, Depends(require_owner)]


@router.get("/accounts", response_model=AccountListOut)
@handle_api_exceptions("list ledger accounts", logger)
async def list_accounts(principal: CurrentPrincipal) -> AccountListOut:
    """Every account recorded by the caller's sync (REAL and SIMULATE alike)."""
    rows = await service.list_accounts(principal.user_id)
    return AccountListOut(accounts=[AccountOut.model_validate(r) for r in rows])


@router.get("/accounts/{acc_id}/snapshot", response_model=SnapshotOut)
@handle_api_exceptions("read ledger snapshot", logger)
async def latest_snapshot(
    acc_id: int, principal: CurrentPrincipal, trd_env: str | None = None
) -> SnapshotOut:
    """The account's latest funds snapshot."""
    try:
        row = await service.latest_snapshot(principal.user_id, acc_id, trd_env)
    except LedgerForbidden:
        raise HTTPException(status_code=403, detail="Forbidden") from None
    if row is None:
        raise HTTPException(status_code=404, detail="No snapshot for account")
    return SnapshotOut.model_validate(row)


@router.get("/accounts/{acc_id}/positions", response_model=PositionListOut)
@handle_api_exceptions("read ledger positions", logger)
async def latest_positions(
    acc_id: int, principal: CurrentPrincipal, trd_env: str | None = None
) -> PositionListOut:
    """Positions recorded in the account's latest snapshot."""
    try:
        snapshot_id, rows = await service.latest_positions(
            principal.user_id, acc_id, trd_env
        )
    except LedgerForbidden:
        raise HTTPException(status_code=403, detail="Forbidden") from None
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
    principal: CurrentPrincipal,
    trd_env: str | None = None,
    limit: int = 200,
) -> OrderListOut:
    """Orders seen for the account, most recently updated first."""
    try:
        rows = await service.list_orders(
            principal.user_id, acc_id, trd_env, max(1, min(limit, 1000))
        )
    except LedgerForbidden:
        raise HTTPException(status_code=403, detail="Forbidden") from None
    return OrderListOut(orders=[OrderOut.model_validate(r) for r in rows])


@router.get("/sync-runs", response_model=SyncRunListOut)
@handle_api_exceptions("list ledger sync runs", logger)
async def list_sync_runs(
    principal: CurrentPrincipal, limit: int = 20
) -> SyncRunListOut:
    """Recent sync passes for the caller, newest first."""
    rows = await service.list_sync_runs(principal.user_id, max(1, min(limit, 200)))
    return SyncRunListOut(runs=[SyncRunOut.model_validate(r) for r in rows])


@router.get("/findings", response_model=FindingListOut)
@handle_api_exceptions("list reconciliation findings", logger)
async def list_findings(
    principal: CurrentPrincipal,
    run_id: int | None = None,
    acc_id: int | None = None,
    trd_env: str | None = None,
    kind: str | None = None,
    severity: str | None = None,
    limit: int = 100,
) -> FindingListOut:
    """Reconciliation findings for the caller, newest first; filters optional."""
    rows = await service.list_findings(
        principal.user_id,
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
async def sync_ledger(principal: Owner) -> SyncResultOut:
    """Owner only: run one sync pass against OpenD and store the result."""
    try:
        result = await service.sync_ledger(principal.user_id)
    except SyncInProgress:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "A ledger sync is already running",
                "type": "sync_in_progress",
            },
        ) from None
    return SyncResultOut.model_validate(result)

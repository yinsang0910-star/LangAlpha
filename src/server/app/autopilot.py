"""Autopilot API (/api/v1/autopilot).

Owner-scoped: every read and write filters by the caller's user id; another
owner's order answers 403 and a missing one 404. Approving or rejecting an
order requires a person's session; reads also allow other owner tokens.

- GET  /api/v1/autopilot/config            (owner's config, account masked)
- GET  /api/v1/autopilot/runs
- GET  /api/v1/autopilot/orders?state=...
- POST /api/v1/autopilot/orders/{id}/approve
- POST /api/v1/autopilot/orders/{id}/reject
- POST /api/v1/autopilot/orders/{id}/reconcile
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.autopilot import (
    AutopilotConfigOut,
    AutopilotOrderListOut,
    AutopilotOrderOut,
    AutopilotRunListOut,
    AutopilotRunOut,
)
from src.server.services import autopilot as service
from src.server.services.autopilot import AutopilotError
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/autopilot", tags=["Autopilot"])


async def require_session(principal: CurrentPrincipal) -> Principal:
    """Only the owner's session may approve or reject an order."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may approve or reject an autopilot order",
                "type": "forbidden_for_token",
            },
        )
    return principal


SessionOwner = Annotated[Principal, Depends(require_session)]


def _http_error(exc: AutopilotError) -> HTTPException:
    status = {
        "not_found": 404,
        "forbidden": 403,
        "invalid": 422,
        "config_missing": 422,
        "conflict": 409,
    }.get(exc.code, 400)
    return HTTPException(
        status_code=status, detail={"message": exc.message, "type": exc.code}
    )


def _masked_account(account_id: str) -> str:
    tail = account_id[-4:] if len(account_id) > 4 else ""
    return "*" * max(0, len(account_id) - len(tail)) + tail


def _public_order(row: dict) -> dict:
    return {**row, "account_id": _masked_account(str(row["account_id"]))}


@router.get("/config", response_model=AutopilotConfigOut)
@handle_api_exceptions("read autopilot config", logger)
async def get_config(principal: CurrentPrincipal) -> AutopilotConfigOut:
    """The caller's autopilot config, with the account id masked."""
    try:
        cfg = await service.load_config(principal.user_id)
    except AutopilotError as exc:
        raise _http_error(exc) from None
    return AutopilotConfigOut.model_validate(
        {**cfg, "account_id": _masked_account(cfg["account_id"])}
    )


@router.get("/runs", response_model=AutopilotRunListOut)
@handle_api_exceptions("list autopilot runs", logger)
async def list_runs(
    principal: CurrentPrincipal, limit: int = 100
) -> AutopilotRunListOut:
    """The caller's autopilot runs, newest first."""
    rows = await service.list_runs(principal.user_id, limit=limit)
    return AutopilotRunListOut(runs=[AutopilotRunOut.model_validate(r) for r in rows])


@router.get("/orders", response_model=AutopilotOrderListOut)
@handle_api_exceptions("list autopilot orders", logger)
async def list_orders(
    principal: CurrentPrincipal, state: str | None = None, limit: int = 100
) -> AutopilotOrderListOut:
    """The caller's order intents, newest first; optional state filter."""
    try:
        rows = await service.list_orders(
            principal.user_id, state=state, limit=limit
        )
    except AutopilotError as exc:
        raise _http_error(exc) from None
    return AutopilotOrderListOut(
        orders=[AutopilotOrderOut.model_validate(_public_order(r)) for r in rows]
    )


@router.post("/orders/{order_id}/approve", response_model=AutopilotOrderOut)
@handle_api_exceptions("approve autopilot order", logger)
async def approve_order(
    principal: SessionOwner, order_id: str
) -> AutopilotOrderOut:
    """Approve an awaiting_approval order and submit it to OpenD."""
    try:
        row = await service.approve_order(order_id, principal.user_id)
    except AutopilotError as exc:
        raise _http_error(exc) from None
    return AutopilotOrderOut.model_validate(_public_order(row))


@router.post("/orders/{order_id}/reject", response_model=AutopilotOrderOut)
@handle_api_exceptions("reject autopilot order", logger)
async def reject_order(principal: SessionOwner, order_id: str) -> AutopilotOrderOut:
    """Reject an awaiting_approval order."""
    try:
        row = await service.reject_order(order_id, principal.user_id)
    except AutopilotError as exc:
        raise _http_error(exc) from None
    return AutopilotOrderOut.model_validate(_public_order(row))


@router.post("/orders/{order_id}/reconcile", response_model=AutopilotOrderOut)
@handle_api_exceptions("reconcile autopilot order", logger)
async def reconcile_order(
    principal: SessionOwner, order_id: str
) -> AutopilotOrderOut:
    """Resolve an outcome_unknown order against recent broker orders."""
    try:
        row = await service.reconcile_order(order_id, principal.user_id)
    except AutopilotError as exc:
        raise _http_error(exc) from None
    return AutopilotOrderOut.model_validate(_public_order(row))

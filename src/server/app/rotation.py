"""Rotation API (/api/v1/rotation).

Owner-scoped: the owner is always the session user, never taken from the body.
Running a rotation requires a person's session; reads also allow other owner
tokens. The first version takes its market data from the request body
(``snapshots`` and ``bars_by_code``); no data provider is wired yet.

- POST /api/v1/rotation/run
- POST /api/v1/rotation/compare
- GET  /api/v1/rotation/runs
- GET  /api/v1/rotation/runs/{run_id}
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.rotation import (
    RotationCompareIn,
    RotationRunDetailOut,
    RotationRunIn,
    RotationRunListOut,
    RotationRunOut,
)
from src.server.services import rotation as service
from src.server.services import rotation_review as review
from src.server.services.rotation import RotationError
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/rotation", tags=["Rotation"])


async def require_session(principal: CurrentPrincipal) -> Principal:
    """Only the owner's session may run a rotation."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may run a rotation",
                "type": "forbidden_for_token",
            },
        )
    return principal


SessionOwner = Annotated[Principal, Depends(require_session)]


def _http_error(exc: RotationError) -> HTTPException:
    status = {
        "not_found": 404,
        "forbidden": 403,
        "invalid": 422,
        "config_missing": 422,
    }.get(exc.code, 400)
    return HTTPException(
        status_code=status, detail={"message": exc.message, "type": exc.code}
    )


def _data_required(message: str) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": f"需提供数据: {message}", "type": "data_required"},
    )


@router.post("/run", response_model=RotationRunDetailOut)
@handle_api_exceptions("run rotation", logger)
async def run_rotation(
    principal: SessionOwner, body: RotationRunIn
) -> RotationRunDetailOut:
    """Score the supplied universe and persist one rotation run."""
    if body.symbols is not None and not body.bars_by_code and not body.current_symbols:
        raise _data_required(
            "symbols 只指定标的范围；第一版不自动抓取行情，请同时提供 bars_by_code"
        )
    if not body.snapshots and not body.current_symbols:
        raise _data_required("需要 snapshots（code、last_price、turnover）")
    snapshots = body.snapshots
    if body.symbols is not None:
        wanted = {code.strip() for code in body.symbols}
        snapshots = [s for s in snapshots if str(s.get("code", "")).strip() in wanted]
    try:
        row = await service.run_rotation(
            principal.user_id,
            body.current_symbols,
            snapshots,
            body.bars_by_code,
            body.as_of,
            trigger="api",
            closed_bars_only=body.closed_bars_only,
        )
    except RotationError as exc:
        raise _http_error(exc) from None
    return RotationRunDetailOut.model_validate(row)


@router.post("/compare")
@handle_api_exceptions("compare rotation", logger)
async def compare_rotation(
    principal: CurrentPrincipal, body: RotationCompareIn
) -> dict[str, Any]:
    """Compare executing the given rotation vs holding the initial portfolio."""
    try:
        return review.compare_rotation(
            body.initial_holdings,
            body.actions,
            body.prices_start,
            body.prices_end,
            body.cash_start,
            budget=body.budget,
            cost_bps=body.cost_bps,
            lot_sizes=body.lot_sizes,
            multipliers=body.multipliers,
        )
    except RotationError as exc:
        raise _http_error(exc) from None


@router.get("/runs", response_model=RotationRunListOut)
@handle_api_exceptions("list rotation runs", logger)
async def list_runs(
    principal: CurrentPrincipal, limit: int = 100
) -> RotationRunListOut:
    """The caller's rotation runs, newest first."""
    rows = await service.list_runs(principal.user_id, limit=limit)
    return RotationRunListOut(runs=[RotationRunOut.model_validate(r) for r in rows])


@router.get("/runs/{run_id}", response_model=RotationRunDetailOut)
@handle_api_exceptions("read rotation run", logger)
async def get_run(principal: CurrentPrincipal, run_id: str) -> RotationRunDetailOut:
    """One rotation run with its per-code items."""
    try:
        row = await service.get_run(principal.user_id, run_id)
    except RotationError as exc:
        raise _http_error(exc) from None
    return RotationRunDetailOut.model_validate(row)

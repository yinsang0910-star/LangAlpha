"""Paper trial ledger API (/api/v1/paper-trials).

Owner-scoped: every read and write filters by the caller's user id; another
owner's trial answers 403 and a missing one 404. Creating/updating and recording
fills require a person's session; reads also allow other owner tokens.

- GET  /api/v1/paper-trials
- POST /api/v1/paper-trials
- GET  /api/v1/paper-trials/{trial_id}            (positions + trades + summary)
- POST /api/v1/paper-trials/{trial_id}/open
- POST /api/v1/paper-trials/{trial_id}/close
- POST /api/v1/paper-trials/{trial_id}/state
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.paper_trials import (
    PaperPositionCloseIn,
    PaperPositionOpenIn,
    PaperPositionOut,
    PaperTradeOut,
    PaperTrialCreateIn,
    PaperTrialDetailOut,
    PaperTrialListOut,
    PaperTrialOut,
    PaperTrialStateIn,
)
from src.server.services import paper_trials as service
from src.server.services.paper_trials import PaperTrialError
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/paper-trials", tags=["Paper Trials"])


async def require_session(principal: CurrentPrincipal) -> Principal:
    """Only the owner's session may change a paper trial."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may change a paper trial",
                "type": "forbidden_for_token",
            },
        )
    return principal


SessionOwner = Annotated[Principal, Depends(require_session)]


def _http_error(exc: PaperTrialError) -> HTTPException:
    status = {"not_found": 404, "forbidden": 403, "invalid": 422}.get(exc.code, 400)
    return HTTPException(
        status_code=status, detail={"message": exc.message, "type": exc.code}
    )


@router.get("", response_model=PaperTrialListOut)
@handle_api_exceptions("list paper trials", logger)
async def list_trials(
    principal: CurrentPrincipal, state: str | None = None, limit: int = 100
) -> PaperTrialListOut:
    """The caller's paper trials, newest first; optional state filter."""
    try:
        rows = await service.list_trials(
            principal.user_id, state=state, limit=limit
        )
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperTrialListOut(trials=[PaperTrialOut.model_validate(r) for r in rows])


@router.post("", response_model=PaperTrialDetailOut)
@handle_api_exceptions("create paper trial", logger)
async def create_trial(
    principal: SessionOwner, body: PaperTrialCreateIn
) -> PaperTrialDetailOut:
    """Create a running paper trial, optionally linked to a strategy trial."""
    try:
        row = await service.create_trial(principal.user_id, body.model_dump())
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperTrialDetailOut.model_validate(
        {
            **row,
            "positions": [],
            "trades": [],
            "summary": service.compute_summary([], 0),
        }
    )


@router.get("/{trial_id}", response_model=PaperTrialDetailOut)
@handle_api_exceptions("read paper trial", logger)
async def get_trial(
    principal: CurrentPrincipal, trial_id: str
) -> PaperTrialDetailOut:
    """One trial with its positions, closed trades and summary."""
    try:
        row = await service.get_trial(principal.user_id, trial_id)
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperTrialDetailOut.model_validate(row)


@router.post("/{trial_id}/open", response_model=PaperPositionOut)
@handle_api_exceptions("open paper position", logger)
async def open_position(
    principal: SessionOwner, trial_id: str, body: PaperPositionOpenIn
) -> PaperPositionOut:
    """Open one simulated position in a running trial."""
    try:
        row = await service.record_open(
            principal.user_id, trial_id, body.model_dump()
        )
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperPositionOut.model_validate(row)


@router.post("/{trial_id}/close", response_model=PaperTradeOut)
@handle_api_exceptions("close paper position", logger)
async def close_position(
    principal: SessionOwner, trial_id: str, body: PaperPositionCloseIn
) -> PaperTradeOut:
    """Close an open position and record the resulting paper trade."""
    try:
        row = await service.record_close(
            principal.user_id, trial_id, body.position_id, body.model_dump()
        )
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperTradeOut.model_validate(row)


@router.post("/{trial_id}/state", response_model=PaperTrialOut)
@handle_api_exceptions("set paper trial state", logger)
async def set_state(
    principal: SessionOwner, trial_id: str, body: PaperTrialStateIn
) -> PaperTrialOut:
    """Move a trial between running, stopped and completed."""
    try:
        row = await service.set_state(principal.user_id, trial_id, body.state)
    except PaperTrialError as exc:
        raise _http_error(exc) from None
    return PaperTrialOut.model_validate(row)

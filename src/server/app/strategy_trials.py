"""Strategy trial validation API (/api/v1/validation).

Owner-scoped like the ledger: every read and write filters by the caller's
user id; another owner's trial answers 403 and a missing one 404. Creating a
trial and running it require a person's session; reads also allow other owner
tokens.

- GET  /api/v1/validation/trials
- POST /api/v1/validation/trials
- GET  /api/v1/validation/trials/{trial_id}
- POST /api/v1/validation/trials/{trial_id}/run
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.strategy_trials import (
    TrialCreateIn,
    TrialDetailOut,
    TrialListOut,
    TrialOut,
    TrialRunOut,
)
from src.server.services import strategy_trials as service
from src.server.services.strategy_trials import TrialError
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/validation", tags=["Validation"])


async def require_session(principal: CurrentPrincipal) -> Principal:
    """Only the owner's session may create or run a trial."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may create or run a trial",
                "type": "forbidden_for_token",
            },
        )
    return principal


SessionOwner = Annotated[Principal, Depends(require_session)]


def _http_error(exc: TrialError) -> HTTPException:
    status = {"not_found": 404, "forbidden": 403, "invalid": 422}.get(exc.code, 400)
    return HTTPException(
        status_code=status, detail={"message": exc.message, "type": exc.code}
    )


@router.get("/trials", response_model=TrialListOut)
@handle_api_exceptions("list strategy trials", logger)
async def list_trials(
    principal: CurrentPrincipal, state: str | None = None, limit: int = 100
) -> TrialListOut:
    """The caller's trials, newest first; optional state filter."""
    rows = await service.list_trials(principal.user_id, state=state, limit=limit)
    return TrialListOut(trials=[TrialOut.model_validate(r) for r in rows])


@router.post("/trials", response_model=TrialDetailOut)
@handle_api_exceptions("create strategy trial", logger)
async def create_trial(principal: SessionOwner, body: TrialCreateIn) -> TrialDetailOut:
    """Create a draft strategy trial in its experiment family."""
    try:
        row = await service.create_trial(principal.user_id, body.model_dump())
    except TrialError as exc:
        raise _http_error(exc) from None
    return TrialDetailOut.model_validate({**row, "runs": []})


@router.get("/trials/{trial_id}", response_model=TrialDetailOut)
@handle_api_exceptions("read strategy trial", logger)
async def get_trial(principal: CurrentPrincipal, trial_id: str) -> TrialDetailOut:
    """One trial with its validation runs, newest first."""
    try:
        row = await service.get_trial(principal.user_id, trial_id)
    except TrialError as exc:
        raise _http_error(exc) from None
    return TrialDetailOut.model_validate(row)


@router.post("/trials/{trial_id}/run", response_model=TrialRunOut)
@handle_api_exceptions("run strategy trial", logger)
async def run_trial(
    principal: SessionOwner, trial_id: str, as_of: datetime | None = None
) -> TrialRunOut:
    """Run one backtest + five-layer validation pass and store the run."""
    try:
        row = await service.run_trial(principal.user_id, trial_id, as_of=as_of)
    except TrialError as exc:
        raise _http_error(exc) from None
    return TrialRunOut.model_validate(row)

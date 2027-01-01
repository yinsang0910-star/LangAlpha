"""Allocation planning API (/api/v1/allocation).

The owner always comes from the authenticated principal, never the body.
Planning requires a person's session; reading the active config allows other
owner tokens. No threshold has a hardcoded default: a missing active private
asset with scope ``{"allocation": "config"}`` answers 422 ``config_missing``.

- POST /api/v1/allocation/plan
- GET  /api/v1/allocation/config
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.allocation import (
    AllocationConfigOut,
    AllocationPlanIn,
    AllocationPlanOut,
    StrategyAllocationOut,
)
from src.server.services import allocation as service
from src.server.services.allocation import AllocationError
from src.server.utils.api import handle_api_exceptions

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/allocation", tags=["Allocation"])


async def require_session(principal: CurrentPrincipal) -> Principal:
    """Only the owner's session may plan an allocation."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may plan an allocation",
                "type": "forbidden_for_token",
            },
        )
    return principal


SessionOwner = Annotated[Principal, Depends(require_session)]


def _http_error(exc: AllocationError) -> HTTPException:
    status = {
        "not_found": 404,
        "forbidden": 403,
        "invalid": 422,
        "config_missing": 422,
    }.get(exc.code, 400)
    return HTTPException(
        status_code=status, detail={"message": exc.message, "type": exc.code}
    )


class AccountPlanIn(AllocationPlanIn):
    """One account/currency. Cash includes frozen funds. Pending orders are included in frozen."""

    as_of: datetime | None = None
    account_id: str | None = None
    currency: str | None = None
    cash: float | None = None
    frozen: float = 0
    invested: dict[str, float] | None = None
    pending: dict[str, float] | None = None


class StrategyBudget(StrategyAllocationOut):
    invested: float
    pending: float
    available_amount: float | None


class AccountPlanOut(AllocationPlanOut):
    account_id: str | None
    currency: str | None
    cash: float | None
    frozen: float
    available_cash: float | None
    strategies: list[StrategyBudget]


@router.post("/plan", response_model=AccountPlanOut)
@handle_api_exceptions("plan capital allocation", logger)
async def plan_allocation(
    principal: SessionOwner, body: AccountPlanIn
) -> AccountPlanOut:
    """Plan an allocation from the supplied config or the owner's active policy."""
    try:
        plan = await service.plan_allocation(
            principal.user_id, **body.model_dump(exclude_unset=True)
        )
    except AllocationError as exc:
        raise _http_error(exc) from None
    return AccountPlanOut.model_validate(plan)


@router.get("/config", response_model=AllocationConfigOut)
@handle_api_exceptions("read allocation config", logger)
async def get_config(principal: CurrentPrincipal) -> AllocationConfigOut:
    """The owner's active allocation config from private assets."""
    try:
        config = await service.load_allocation_config(principal.user_id)
    except AllocationError as exc:
        raise _http_error(exc) from None
    return AllocationConfigOut(config=config)

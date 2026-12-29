"""The owner's private assets API (/api/v1/private-assets).

Anyone the server admits (a person's session, a computer's agent token, the
system's service token) may list, read, search, propose candidates and record
usage. Approve, reject and rollback take only a person's session: an agent or
the system can propose, never make a constraint effective.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from src.server.dependencies.principal import CurrentPrincipal, Principal
from src.server.models.private_assets import (
    ApproveIn,
    AssetListOut,
    AssetOut,
    EventListOut,
    EventOut,
    ProposalIn,
    RejectIn,
    RevisionIn,
    RollbackIn,
    UsageIn,
    UsageOut,
    VersionListOut,
    VersionOut,
)
from src.server.services import private_assets as assets

router = APIRouter(prefix="/api/v1/private-assets", tags=["Private assets"])

_STATUS = {"not_found": 404, "conflict": 409, "invalid_request": 422}


def _http(error: assets.PrivateAssetError) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(error.code, 422),
        detail={"message": error.message, "type": error.code},
    )


async def require_owner(principal: CurrentPrincipal) -> Principal:
    """Only a person's session is the owner; tokens (agent/system) are refused."""
    if principal.auth != "session":
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Only the owner may approve, reject or roll back private assets",
                "type": "forbidden_for_token",
            },
        )
    return principal


Owner = Annotated[Principal, Depends(require_owner)]


def _role(principal: Principal) -> str:
    if principal.auth == "session":
        return "owner"
    if principal.auth == "service":
        return "system"
    return "agent"


def _bad_scope() -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": "scope must be a JSON object", "type": "invalid_request"},
    )


def _scope(raw: str | None) -> dict[str, Any] | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise _bad_scope() from None
    if not isinstance(parsed, dict):
        raise _bad_scope()
    return parsed


@router.get("", response_model=AssetListOut)
async def list_assets(
    principal: CurrentPrincipal,
    kind: Annotated[list[str] | None, Query()] = None,
    scope: Annotated[
        str | None, Query(description="JSON object the asset scope must contain")
    ] = None,
    as_of: Annotated[datetime | None, Query()] = None,
    status: Annotated[
        Literal["active", "candidate", "all"],
        Query(description="active (in force now), candidate (pending approval) or all"),
    ] = "active",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AssetListOut:
    """The owner's assets for a status view; active-only by default."""
    try:
        found = await assets.list_assets(
            principal.user_id,
            status=status,
            kinds=kind,
            scope=_scope(scope),
            as_of=as_of,
            limit=limit,
            offset=offset,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetListOut(assets=[AssetOut.model_validate(a) for a in found])


@router.get("/search", response_model=AssetListOut)
async def search_assets(
    principal: CurrentPrincipal,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    kind: Annotated[list[str] | None, Query()] = None,
    scope: Annotated[
        str | None, Query(description="JSON object the asset scope must contain")
    ] = None,
    as_of: Annotated[datetime | None, Query()] = None,
    status: Annotated[
        Literal["active", "candidate", "all"],
        Query(description="active (in force now), candidate (pending approval) or all"),
    ] = "active",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AssetListOut:
    """Full-text search over the owner's assets for a status view."""
    try:
        found = await assets.search(
            principal.user_id,
            q,
            status=status,
            kinds=kind,
            scope=_scope(scope),
            as_of=as_of,
            limit=limit,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetListOut(assets=[AssetOut.model_validate(a) for a in found])


@router.post("", response_model=AssetOut, status_code=201)
async def propose_asset(body: ProposalIn, principal: CurrentPrincipal) -> AssetOut:
    """Propose a new asset. It stays a candidate until the owner approves it."""
    try:
        row = await assets.create_proposal(
            principal.user_id,
            created_by=_role(principal),
            kind=body.kind,
            title=body.title,
            body=body.body,
            structured=body.structured,
            evidence=body.evidence,
            scope=body.scope,
            change_reason=body.change_reason,
            effective_from=body.effective_from,
            effective_to=body.effective_to,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.get("/{asset_id}", response_model=AssetOut)
async def get_asset(
    asset_id: str,
    principal: CurrentPrincipal,
    as_of: Annotated[datetime | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> AssetOut:
    """One asset's version in force at ``as_of``; ``include_inactive`` reads the head as stored."""
    try:
        row = await assets.get_asset(
            principal.user_id, asset_id, as_of=as_of, include_inactive=include_inactive
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.get("/{asset_id}/versions", response_model=VersionListOut)
async def list_versions(asset_id: str, principal: CurrentPrincipal) -> VersionListOut:
    """Every version of the asset, newest first (append-only history)."""
    try:
        rows = await assets.list_versions(principal.user_id, asset_id)
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return VersionListOut(versions=[VersionOut.model_validate(v) for v in rows])


@router.get("/{asset_id}/events", response_model=EventListOut)
async def list_events(asset_id: str, principal: CurrentPrincipal) -> EventListOut:
    """The asset's audit trail, newest first."""
    try:
        rows = await assets.list_events(principal.user_id, asset_id)
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return EventListOut(events=[EventOut.model_validate(e) for e in rows])


@router.post("/{asset_id}/proposals", response_model=AssetOut, status_code=201)
async def propose_revision(
    asset_id: str, body: RevisionIn, principal: CurrentPrincipal
) -> AssetOut:
    """Propose a new candidate version of an existing asset; the active head stays."""
    try:
        row = await assets.create_proposal(
            principal.user_id,
            created_by=_role(principal),
            title=body.title,
            body=body.body,
            structured=body.structured,
            evidence=body.evidence,
            scope=body.scope,
            change_reason=body.change_reason,
            effective_from=body.effective_from,
            effective_to=body.effective_to,
            asset_id=asset_id,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.post("/{asset_id}/approve", response_model=AssetOut)
async def approve(asset_id: str, body: ApproveIn, principal: Owner) -> AssetOut:
    """Owner only: promote the candidate into a new active version; the old head is superseded."""
    try:
        row = await assets.approve(
            principal.user_id,
            asset_id,
            approved_by=principal.user_id,
            version_no=body.version_no,
            effective_from=body.effective_from,
            effective_to=body.effective_to,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.post("/{asset_id}/reject", response_model=AssetOut)
async def reject(asset_id: str, body: RejectIn, principal: Owner) -> AssetOut:
    """Owner only: reject a candidate version."""
    try:
        row = await assets.reject(
            principal.user_id,
            asset_id,
            version_no=body.version_no,
            reason=body.reason,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.post("/{asset_id}/rollback", response_model=AssetOut)
async def rollback(asset_id: str, body: RollbackIn, principal: Owner) -> AssetOut:
    """Owner only: reactivate historical version content under a new version number."""
    try:
        row = await assets.rollback(
            principal.user_id,
            asset_id,
            to_version_no=body.to_version_no,
            approved_by=principal.user_id,
            effective_from=body.effective_from,
            effective_to=body.effective_to,
            reason=body.reason,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return AssetOut.model_validate(row)


@router.post("/{asset_id}/usage", response_model=UsageOut, status_code=201)
async def record_usage(
    asset_id: str, body: UsageIn, principal: CurrentPrincipal
) -> UsageOut:
    """Record which decision/answer/backtest used which version, and its outcome."""
    try:
        row = await assets.record_usage(
            principal.user_id,
            asset_id,
            used_by=body.used_by,
            version_no=body.version_no,
            context=body.context,
            outcome=body.outcome,
            used_at=body.used_at,
        )
    except assets.PrivateAssetError as e:
        raise _http(e) from None
    return UsageOut.model_validate(row)

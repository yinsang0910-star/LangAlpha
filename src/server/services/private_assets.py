"""The owner's private assets: proposals, approval, rollback, PIT reads, search, usage.

The rule is one-way: an agent or the system may only propose a candidate;
only the owner's approval turns content into an active, effective version.
Every decision leaves an event row (``database/private_assets.py``). Reads
default to point-in-time: what was in force at ``as_of`` (now by default).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from src.server.database import private_assets as db

KINDS = (
    "principle",
    "framework_rule",
    "framework",
    "parameter_threshold",
    "parameter",
    "strategy_version",
    "hypothesis",
    "review_case",
    "review",
    "private_note",
    "note",
    "constraint",
    "policy",
)
#: Kinds that are operating constraints/rules a strategy must obey. Read by
#: strategy-side callers through ``active_policies`` and injected into a turn.
CONSTRAINT_KINDS = (
    "principle",
    "framework_rule",
    "framework",
    "parameter_threshold",
    "parameter",
    "strategy_version",
    "constraint",
    "policy",
)
ROLES = ("owner", "system", "agent")
#: Listing views: what is in force now, pending candidates, or both.
ASSET_STATUS_FILTERS = ("active", "candidate", "all")

_USED_BY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*:\S+.*$")


class PrivateAssetError(Exception):
    """A refused private-asset operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _invalid(message: str) -> PrivateAssetError:
    return PrivateAssetError("invalid_request", message)


def _utc(value: datetime | None) -> datetime | None:
    """A datetime as UTC-aware: naive inputs are read as UTC, aware converted."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def content_hash(title: str, body: str, structured: dict) -> str:
    """SHA-256 of the canonical content (title, body, structured)."""
    payload = json.dumps(
        {"title": title, "body": body or "", "structured": structured or {}},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _as_of(value: datetime | None) -> datetime:
    return _utc(value) or datetime.now(UTC)


def _window(
    effective_from: datetime | None, effective_to: datetime | None
) -> tuple[datetime | None, datetime | None]:
    start, end = _utc(effective_from), _utc(effective_to)
    if start and end and end <= start:
        raise _invalid("effective_to must be after effective_from")
    return start, end


def _asset_id(value: str) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise PrivateAssetError("not_found", "No such private asset") from None


def _validate_text(
    *,
    title: str | None,
    structured: dict | None,
    evidence: list | None,
    scope: dict | None,
) -> None:
    if not (title or "").strip():
        raise _invalid("title must not be blank")
    for name, value, kind in (
        ("structured", structured, dict),
        ("scope", scope, dict),
        ("evidence", evidence, list),
    ):
        if value is not None and not isinstance(value, kind):
            raise _invalid(f"{name} must be a {'list' if kind is list else 'object'}")


def _refuse(result: dict[str, Any]) -> dict[str, Any]:
    """Raise for a database refusal, else return the row."""
    error = result.get("error")
    if error is None:
        return result
    if error in ("not_found", "not_found_target"):
        raise PrivateAssetError("not_found", "No such private asset or version")
    if error == "not_approved":
        raise _invalid("Usage can only be recorded against an approved version")
    if error == "no_candidate":
        raise PrivateAssetError("conflict", "No candidate version to decide")
    if error == "invalid_window":
        raise _invalid("effective_to must be after effective_from")
    raise PrivateAssetError("invalid_request", str(error))


def _checked_status(status: str | None) -> str:
    """Validate a listing status filter; None keeps the active-only default."""
    value = (status or "active").strip().lower()
    if value not in ASSET_STATUS_FILTERS:
        raise _invalid(f"status must be one of: {', '.join(ASSET_STATUS_FILTERS)}")
    return value


def _checked_kinds(kinds: list[str] | None) -> list[str] | None:
    """Validate an optional kind filter: None is no filter, [] is refused."""
    if kinds is None:
        return None
    if not kinds:
        raise _invalid("kinds must not be empty when given")
    for kind in kinds:
        if kind not in KINDS:
            raise _invalid(f"unknown kind: {kind}")
    return kinds


async def list_assets(
    owner_id: str,
    *,
    status: str | None = "active",
    kinds: list[str] | None = None,
    scope: dict | None = None,
    as_of: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    return await db.list_assets(
        owner_id=owner_id,
        as_of=_as_of(as_of),
        status=_checked_status(status),
        kinds=_checked_kinds(kinds),
        scope=scope,
        limit=limit,
        offset=offset,
    )


async def get_asset(
    owner_id: str,
    asset_id: str,
    *,
    as_of: datetime | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    found = await db.get_asset(
        asset_id=_asset_id(asset_id),
        owner_id=owner_id,
        as_of=None if include_inactive else _as_of(as_of),
        include_inactive=include_inactive,
    )
    if found is None:
        raise PrivateAssetError("not_found", "No such private asset at that time")
    return found


async def list_versions(owner_id: str, asset_id: str) -> list[dict[str, Any]]:
    found = await db.list_versions(_asset_id(asset_id), owner_id)
    if found is None:
        raise PrivateAssetError("not_found", "No such private asset")
    return found


async def list_events(owner_id: str, asset_id: str) -> list[dict[str, Any]]:
    found = await db.list_events(_asset_id(asset_id), owner_id)
    if found is None:
        raise PrivateAssetError("not_found", "No such private asset")
    return found


async def create_proposal(
    owner_id: str,
    *,
    created_by: str,
    kind: str | None = None,
    title: str,
    body: str = "",
    structured: dict | None = None,
    evidence: list | None = None,
    scope: dict | None = None,
    change_reason: str | None = None,
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
    asset_id: str | None = None,
) -> dict[str, Any]:
    """Propose a new asset (no ``asset_id``) or a candidate revision of one."""
    if created_by not in ROLES:
        raise _invalid(f"unknown created_by: {created_by}")
    structured = structured or {}
    evidence = evidence or []
    scope = scope or {}
    _validate_text(title=title, structured=structured, evidence=evidence, scope=scope)
    start, end = _window(effective_from, effective_to)
    digest = content_hash(title, body, structured)
    if asset_id is not None:
        if scope:
            raise _invalid("scope is set when the asset is created, not by a revision")
        row = await db.add_candidate_version(
            asset_id=_asset_id(asset_id),
            owner_id=owner_id,
            title=title,
            body=body or "",
            structured=structured,
            content_hash=digest,
            evidence=evidence,
            change_reason=change_reason,
            changed_by=created_by,
            effective_from=start,
            effective_to=end,
        )
        if row is None:
            raise PrivateAssetError("not_found", "No such private asset")
        return row
    if kind not in KINDS:
        raise _invalid(f"kind must be one of: {', '.join(KINDS)}")
    return await db.create_asset_with_candidate(
        owner_id=owner_id,
        kind=kind,
        title=title,
        body=body or "",
        structured=structured,
        content_hash=digest,
        evidence=evidence,
        change_reason=change_reason,
        created_by=created_by,
        scope=scope,
        effective_from=start,
        effective_to=end,
    )


async def approve(
    owner_id: str,
    asset_id: str,
    *,
    approved_by: str,
    version_no: int | None = None,
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
) -> dict[str, Any]:
    """Owner decision: the candidate becomes a new active version."""
    start, end = _window(effective_from, effective_to)
    result = await db.approve_candidate(
        asset_id=_asset_id(asset_id),
        owner_id=owner_id,
        version_no=version_no,
        approved_by=approved_by,
        actor="owner",
        effective_from=start,
        effective_to=end,
    )
    return _refuse(result)


async def reject(
    owner_id: str,
    asset_id: str,
    *,
    version_no: int | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Owner decision: refuse a candidate; an active asset keeps its head."""
    result = await db.reject_candidate(
        asset_id=_asset_id(asset_id),
        owner_id=owner_id,
        version_no=version_no,
        actor="owner",
        reason=reason,
    )
    return _refuse(result)


async def rollback(
    owner_id: str,
    asset_id: str,
    *,
    to_version_no: int,
    approved_by: str,
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Owner decision: reactivate historical content under a new version number."""
    start, end = _window(effective_from, effective_to)
    if to_version_no < 1:
        raise _invalid("to_version_no must be positive")
    result = await db.rollback_asset(
        asset_id=_asset_id(asset_id),
        owner_id=owner_id,
        to_version_no=to_version_no,
        approved_by=approved_by,
        actor="owner",
        effective_from=start,
        effective_to=end,
        reason=reason,
    )
    return _refuse(result)


async def search(
    owner_id: str,
    query: str,
    *,
    status: str | None = "active",
    kinds: list[str] | None = None,
    scope: dict | None = None,
    as_of: datetime | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Full-text search over the active, candidate or all assets at ``as_of``."""
    text = (query or "").strip()
    if not text:
        raise _invalid("query must not be blank")
    return await db.search_assets(
        owner_id=owner_id,
        query=text,
        as_of=_as_of(as_of),
        status=_checked_status(status),
        kinds=_checked_kinds(kinds),
        scope=scope,
        limit=limit,
    )


async def record_usage(
    owner_id: str,
    asset_id: str,
    *,
    used_by: str,
    version_no: int | None = None,
    context: dict | None = None,
    outcome: dict | None = None,
    used_at: datetime | None = None,
) -> dict[str, Any]:
    """Record that a decision/answer/backtest used an approved version."""
    if not _USED_BY.match((used_by or "").strip()):
        raise _invalid("used_by must be 'kind:id'")
    if version_no is not None and version_no < 1:
        raise _invalid("version_no must be positive")
    result = await db.record_usage(
        asset_id=_asset_id(asset_id),
        owner_id=owner_id,
        version_no=version_no,
        used_by=used_by.strip(),
        context=context or {},
        outcome=outcome or {},
        used_at=_utc(used_at),
    )
    return _refuse(result)


async def active_policies(
    owner_id: str,
    *,
    as_of: datetime | None = None,
    kinds: list[str] | None = None,
    scope: dict | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Every approved constraint/rule in force at ``as_of`` (now by default).

    Strategy-side backend callers use this instead of hardcoding any rule:
    only active, approved private assets within their effective window are
    returned; candidates and rejected versions never are.
    """
    chosen = list(CONSTRAINT_KINDS) if kinds is None else _checked_kinds(kinds)
    return await db.list_assets(
        owner_id=owner_id,
        as_of=_as_of(as_of),
        kinds=chosen,
        scope=scope,
        limit=limit,
    )

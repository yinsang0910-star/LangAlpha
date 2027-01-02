"""SQL for the owner's private assets: fence, PIT reads, versions, usage and events.

All writes to one asset lock its ``private_asset`` row (``FOR UPDATE``) inside
one transaction, so concurrent approve/reject/rollback on the same asset
serialize (multi-worker safe). Reads at an instant ``as_of`` join the one
version whose half-open window ``[effective_from, effective_to)`` covers it;
approved versions of one asset never overlap, because activating a new one
closes every earlier approved version's window at the new start. A version is
only ever approved, superseded or rolled back, never edited.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def search_document(title: str, body: str | None) -> str:
    """Text indexed for search: title and body, HTML tags stripped (simple config)."""
    text = html.unescape(_TAG.sub(" ", f"{title or ''} {body or ''}"))
    return _SPACE.sub(" ", text).strip()


_COLUMNS = """
    a.asset_id, a.owner_id, a.kind, a.title AS asset_title,
    a.status AS asset_status, a.current_version_no, a.created_by,
    a.effective_from AS asset_effective_from,
    a.effective_to AS asset_effective_to,
    a.scope, a.created_at AS asset_created_at, a.updated_at AS asset_updated_at,
    v.version_no, v.title AS v_title, v.body AS v_body,
    v.structured AS v_structured, v.content_hash AS v_content_hash,
    v.parent_version_no AS v_parent_version_no,
    v.change_reason AS v_change_reason, v.evidence AS v_evidence,
    v.status AS v_status, v.changed_by AS v_changed_by,
    v.approved_by AS v_approved_by, v.approved_at AS v_approved_at,
    v.effective_from AS v_effective_from, v.effective_to AS v_effective_to,
    v.created_at AS v_created_at
"""

_SELECT = (
    f"SELECT {_COLUMNS} FROM private_asset a "
    "JOIN private_asset_version v ON v.asset_id = a.asset_id"
)

# One version per asset: the approved version in force at as_of. The tie-break
# (newest effective_from, then highest version_no) keeps a legacy overlap from
# ever yielding two rows for one asset.
_PIT_JOIN = """
JOIN LATERAL (
    SELECT v.* FROM private_asset_version v
    WHERE v.asset_id = a.asset_id
      AND v.approved_at <= %(as_of)s
      AND v.status IN ('active', 'superseded', 'expired')
      AND v.effective_from IS NOT NULL
      AND v.effective_from <= %(as_of)s
      AND (v.effective_to IS NULL OR %(as_of)s < v.effective_to)
    ORDER BY v.effective_from DESC, v.version_no DESC
    LIMIT 1
) v ON TRUE
"""

# A pending candidate: the latest candidate version, whether it is a new
# proposal (the asset's head) or a revision of an active asset.
_CANDIDATE_JOIN = """
JOIN LATERAL (
    SELECT v.* FROM private_asset_version v
    WHERE v.asset_id = a.asset_id
      AND v.status = 'candidate'
    ORDER BY v.version_no DESC
    LIMIT 1
) v ON TRUE
"""

# Active in force at as_of, otherwise the pending candidate.
_ANY_JOIN = """
JOIN LATERAL (
    SELECT v.* FROM private_asset_version v
    WHERE v.asset_id = a.asset_id
      AND (
        (
          v.approved_at <= %(as_of)s
          AND v.status IN ('active', 'superseded', 'expired')
          AND v.effective_from IS NOT NULL
          AND v.effective_from <= %(as_of)s
          AND (v.effective_to IS NULL OR %(as_of)s < v.effective_to)
        )
        OR v.status = 'candidate'
      )
    ORDER BY (v.status = 'candidate'), v.effective_from DESC NULLS LAST, v.version_no DESC
    LIMIT 1
) v ON TRUE
"""


def _view(status: str) -> tuple[str, str]:
    """Join and ORDER BY for a listing view: active, candidate or all."""
    if status == "candidate":
        return _CANDIDATE_JOIN, "v_created_at DESC, asset_id"
    if status == "all":
        return _ANY_JOIN, "v_effective_from DESC NULLS LAST, v_created_at DESC, asset_id"
    return _PIT_JOIN, "v_effective_from DESC, asset_id"


_QUERY = "websearch_to_tsquery('simple', %(query)s)"
_VERSION_TEXT = (
    "to_tsvector('simple', "
    "regexp_replace(COALESCE(v.title, '') || ' ' || COALESCE(v.body, ''), '<[^>]+>', ' ', 'g'))"
)
_CANDIDATE_TEXT = (
    "to_tsvector('simple', "
    "regexp_replace(COALESCE(cv.title, '') || ' ' || COALESCE(cv.body, ''), '<[^>]+>', ' ', 'g'))"
)


def _search_view(status: str) -> tuple[str, str, str]:
    """Join, match clause and ORDER BY for a search view."""
    join, _ = _view(status)
    if status == "candidate":
        match = f"{_VERSION_TEXT} @@ {_QUERY}"
        order = "rank DESC, v_created_at DESC, asset_id"
    elif status == "all":
        match = (
            f"(a.search @@ {_QUERY} OR EXISTS ("
            "SELECT 1 FROM private_asset_version cv "
            "WHERE cv.asset_id = a.asset_id AND cv.status = 'candidate' "
            f"AND {_CANDIDATE_TEXT} @@ {_QUERY}))"
        )
        order = "rank DESC, v_effective_from DESC NULLS LAST, v_created_at DESC, asset_id"
    else:
        match = f"a.search @@ {_QUERY}"
        order = "rank DESC, v_effective_from DESC, version_no DESC, asset_id"
    return join, match, order


def _asset(row: dict[str, Any]) -> dict[str, Any]:
    """Split a joined asset+version row into the API shape."""
    asset = {
        "asset_id": str(row["asset_id"]),
        "owner_id": row["owner_id"],
        "kind": row["kind"],
        "title": row["asset_title"],
        "status": row["asset_status"],
        "current_version_no": row["current_version_no"],
        "created_by": row["created_by"],
        "effective_from": row["asset_effective_from"],
        "effective_to": row["asset_effective_to"],
        "scope": row["scope"] or {},
        "created_at": row["asset_created_at"],
        "updated_at": row["asset_updated_at"],
    }
    if row.get("version_no") is not None:
        asset["version"] = _version(row)
    return asset


def _version(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "asset_id": str(row["asset_id"]),
        "version_no": row["version_no"],
        "title": row["v_title"],
        "body": row["v_body"],
        "structured": row["v_structured"] or {},
        "content_hash": row["v_content_hash"],
        "parent_version_no": row["v_parent_version_no"],
        "change_reason": row["v_change_reason"],
        "evidence": row["v_evidence"] or [],
        "status": row["v_status"],
        "changed_by": row["v_changed_by"],
        "approved_by": row["v_approved_by"],
        "approved_at": row["v_approved_at"],
        "effective_from": row["v_effective_from"],
        "effective_to": row["v_effective_to"],
        "created_at": row["v_created_at"],
    }


async def _fetch(cur, asset_id: str, version_no: int) -> dict[str, Any] | None:
    await cur.execute(
        _SELECT + " WHERE a.asset_id = %s AND v.version_no = %s",
        (asset_id, version_no),
    )
    row = await cur.fetchone()
    return _asset(row) if row else None


async def _event(cur, asset_id: str, event: str, detail: dict, actor: str) -> None:
    await cur.execute(
        "INSERT INTO private_asset_event (asset_id, event, detail, actor) "
        "VALUES (%s, %s, %s, %s)",
        (asset_id, event, Json(detail), actor),
    )


async def _lock_asset(cur, asset_id: str, owner_id: str) -> dict[str, Any] | None:
    await cur.execute(
        "SELECT * FROM private_asset WHERE asset_id = %s AND owner_id = %s FOR UPDATE",
        (asset_id, owner_id),
    )
    return await cur.fetchone()


async def _candidate(
    cur, asset_id: str, version_no: int | None
) -> dict[str, Any] | None:
    if version_no is None:
        await cur.execute(
            "SELECT * FROM private_asset_version WHERE asset_id = %s "
            "AND status = 'candidate' ORDER BY version_no DESC LIMIT 1 FOR UPDATE",
            (asset_id,),
        )
    else:
        await cur.execute(
            "SELECT * FROM private_asset_version WHERE asset_id = %s "
            "AND version_no = %s AND status = 'candidate' FOR UPDATE",
            (asset_id, version_no),
        )
    return await cur.fetchone()


async def _now(cur) -> datetime:
    await cur.execute("SELECT NOW() AS now")
    return (await cur.fetchone())["now"]


async def _close_versions(cur, asset_id: str, start: datetime) -> list[int]:
    """Supersede the active version and cap every earlier approved version at ``start``.

    A version starting after ``start`` gets an empty window
    (``effective_to = effective_from``); one starting before it is truncated to
    ``min(effective_to, start)``. Each ``as_of`` then matches at most one version.
    """
    await cur.execute(
        "SELECT version_no FROM private_asset_version "
        "WHERE asset_id = %s AND status = 'active' FOR UPDATE",
        (asset_id,),
    )
    superseded = [r["version_no"] for r in await cur.fetchall()]
    await cur.execute(
        """
        UPDATE private_asset_version
        SET status = CASE WHEN status = 'active' THEN 'superseded' ELSE status END,
            effective_to = CASE
                WHEN effective_from IS NULL THEN effective_to
                WHEN %(start)s <= effective_from THEN effective_from
                WHEN effective_to IS NULL OR %(start)s < effective_to THEN %(start)s
                ELSE effective_to
            END
        WHERE asset_id = %(asset)s
          AND approved_at IS NOT NULL
          AND status IN ('active', 'superseded', 'expired')
        """,
        {"asset": asset_id, "start": start},
    )
    return superseded


async def create_asset_with_candidate(
    *,
    owner_id: str,
    kind: str,
    title: str,
    body: str,
    structured: dict,
    content_hash: str,
    evidence: list,
    change_reason: str | None,
    created_by: str,
    scope: dict,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> dict[str, Any]:
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        await cur.execute(
            """
            INSERT INTO private_asset
                (owner_id, kind, title, status, current_version_no,
                 created_by, scope, effective_from, effective_to)
            VALUES (%s, %s, %s, 'candidate', 1, %s, %s, NULL, NULL)
            RETURNING asset_id
            """,
            (owner_id, kind, title, created_by, Json(scope)),
        )
        asset_id = str((await cur.fetchone())["asset_id"])
        await cur.execute(
            """
            INSERT INTO private_asset_version
                (asset_id, version_no, title, body, structured, content_hash,
                 parent_version_no, change_reason, evidence, status, changed_by,
                 effective_from, effective_to)
            VALUES (%s, 1, %s, %s, %s, %s, NULL, %s, %s, 'candidate', %s, %s, %s)
            """,
            (
                asset_id,
                title,
                body,
                Json(structured),
                content_hash,
                change_reason,
                Json(evidence),
                created_by,
                effective_from,
                effective_to,
            ),
        )
        await _event(
            cur,
            asset_id,
            "proposed",
            {"version_no": 1, "kind": kind, "title": title, "created_by": created_by},
            created_by,
        )
        return await _fetch(cur, asset_id, 1)


async def add_candidate_version(
    *,
    asset_id: str,
    owner_id: str,
    title: str,
    body: str,
    structured: dict,
    content_hash: str,
    evidence: list,
    change_reason: str | None,
    changed_by: str,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> dict[str, Any] | None:
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        asset = await _lock_asset(cur, asset_id, owner_id)
        if asset is None:
            return None
        await cur.execute(
            "SELECT COALESCE(MAX(version_no), 0) + 1 AS next "
            "FROM private_asset_version WHERE asset_id = %s",
            (asset_id,),
        )
        next_no = (await cur.fetchone())["next"]
        await cur.execute(
            """
            INSERT INTO private_asset_version
                (asset_id, version_no, title, body, structured, content_hash,
                 parent_version_no, change_reason, evidence, status, changed_by,
                 effective_from, effective_to)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'candidate', %s, %s, %s)
            """,
            (
                asset_id,
                next_no,
                title,
                body,
                Json(structured),
                content_hash,
                asset["current_version_no"],
                change_reason,
                Json(evidence),
                changed_by,
                effective_from,
                effective_to,
            ),
        )
        if asset["status"] in ("draft", "rejected"):
            await cur.execute(
                "UPDATE private_asset SET status = 'candidate', updated_at = NOW() "
                "WHERE asset_id = %s",
                (asset_id,),
            )
        else:
            await cur.execute(
                "UPDATE private_asset SET updated_at = NOW() WHERE asset_id = %s",
                (asset_id,),
            )
        await _event(
            cur,
            asset_id,
            "proposed",
            {
                "version_no": next_no,
                "parent_version_no": asset["current_version_no"],
                "changed_by": changed_by,
            },
            changed_by,
        )
        return await _fetch(cur, asset_id, next_no)


async def list_assets(
    *,
    owner_id: str,
    as_of: datetime,
    status: str = "active",
    kinds: list[str] | None = None,
    scope: dict | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    join, order = _view(status)
    clauses = ["a.owner_id = %(owner)s"]
    if status == "active":
        clauses.append("a.status = 'active'")
    params: dict[str, Any] = {
        "owner": owner_id,
        "as_of": as_of,
        "limit": limit,
        "offset": offset,
    }
    if kinds:
        clauses.append("a.kind = ANY(%(kinds)s)")
        params["kinds"] = kinds
    if scope:
        clauses.append("a.scope @> %(scope)s::jsonb")
        params["scope"] = Json(scope)
    sql = (
        f"SELECT {_COLUMNS} FROM private_asset a {join} "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY {order} "
        "LIMIT %(limit)s OFFSET %(offset)s"
    )
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return [_asset(r) for r in await cur.fetchall()]


async def get_asset(
    *,
    asset_id: str,
    owner_id: str,
    as_of: datetime | None,
    include_inactive: bool = False,
) -> dict[str, Any] | None:
    if include_inactive:
        sql = (
            _SELECT + " WHERE a.asset_id = %s AND a.owner_id = %s "
            "AND v.version_no = a.current_version_no"
        )
        params: tuple = (asset_id, owner_id)
    else:
        sql = (
            f"SELECT {_COLUMNS} FROM private_asset a {_PIT_JOIN} "
            "WHERE a.asset_id = %(asset_id)s AND a.owner_id = %(owner)s "
            "AND a.status = 'active'"
        )
        params = {"asset_id": asset_id, "owner": owner_id, "as_of": as_of}
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        row = await cur.fetchone()
        return _asset(row) if row else None


async def list_versions(asset_id: str, owner_id: str) -> list[dict[str, Any]] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT 1 FROM private_asset WHERE asset_id = %s AND owner_id = %s",
            (asset_id, owner_id),
        )
        if await cur.fetchone() is None:
            return None
        await cur.execute(
            _SELECT + " WHERE a.asset_id = %s AND a.owner_id = %s "
            "ORDER BY v.version_no DESC, v.created_at DESC",
            (asset_id, owner_id),
        )
        return [_version(r) for r in await cur.fetchall()]


async def list_events(asset_id: str, owner_id: str) -> list[dict[str, Any]] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT 1 FROM private_asset WHERE asset_id = %s AND owner_id = %s",
            (asset_id, owner_id),
        )
        if await cur.fetchone() is None:
            return None
        await cur.execute(
            "SELECT event_id, event, detail, actor, at FROM private_asset_event "
            "WHERE asset_id = %s ORDER BY at DESC, event_id DESC",
            (asset_id,),
        )
        return [{**r, "event_id": int(r["event_id"])} for r in await cur.fetchall()]


async def approve_candidate(
    *,
    asset_id: str,
    owner_id: str,
    version_no: int | None,
    approved_by: str,
    actor: str,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> dict[str, Any]:
    """Promote the candidate into a new active version; earlier versions close."""
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        asset = await _lock_asset(cur, asset_id, owner_id)
        if asset is None:
            return {"error": "not_found"}
        cand = await _candidate(cur, asset_id, version_no)
        if cand is None:
            return {"error": "no_candidate"}
        now = await _now(cur)
        start = effective_from or cand["effective_from"] or now
        end = effective_to if effective_to is not None else cand["effective_to"]
        if effective_from is not None and effective_to is None and end and end <= start:
            end = None
        if end is not None and end <= start:
            return {"error": "invalid_window"}
        superseded = await _close_versions(cur, asset_id, start)
        await cur.execute(
            "SELECT COALESCE(MAX(version_no), 0) + 1 AS next "
            "FROM private_asset_version WHERE asset_id = %s",
            (asset_id,),
        )
        next_no = (await cur.fetchone())["next"]
        await cur.execute(
            "UPDATE private_asset_version SET status = 'approved' "
            "WHERE asset_id = %s AND version_no = %s",
            (asset_id, cand["version_no"]),
        )
        await cur.execute(
            """
            INSERT INTO private_asset_version
                (asset_id, version_no, title, body, structured, content_hash,
                 parent_version_no, change_reason, evidence, status, changed_by,
                 approved_by, approved_at, effective_from, effective_to)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s, %s, NOW(), %s, %s)
            """,
            (
                asset_id,
                next_no,
                cand["title"],
                cand["body"],
                Json(cand["structured"]),
                cand["content_hash"],
                cand["version_no"],
                cand["change_reason"],
                Json(cand["evidence"]),
                cand["changed_by"],
                approved_by,
                start,
                end,
            ),
        )
        await cur.execute(
            """
            UPDATE private_asset
            SET status = 'active', current_version_no = %s, title = %s,
                effective_from = %s, effective_to = %s,
                search = to_tsvector('simple', %s), updated_at = NOW()
            WHERE asset_id = %s
            """,
            (
                next_no,
                cand["title"],
                start,
                end,
                search_document(cand["title"], cand["body"]),
                asset_id,
            ),
        )
        await _event(
            cur,
            asset_id,
            "approved",
            {
                "candidate_version_no": cand["version_no"],
                "version_no": next_no,
                "superseded_version_nos": superseded,
                "effective_from": start.isoformat(),
                "effective_to": end.isoformat() if end else None,
            },
            actor,
        )
        return await _fetch(cur, asset_id, next_no)


async def reject_candidate(
    *,
    asset_id: str,
    owner_id: str,
    version_no: int | None,
    actor: str,
    reason: str | None,
) -> dict[str, Any]:
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        asset = await _lock_asset(cur, asset_id, owner_id)
        if asset is None:
            return {"error": "not_found"}
        cand = await _candidate(cur, asset_id, version_no)
        if cand is None:
            return {"error": "no_candidate"}
        await cur.execute(
            "UPDATE private_asset_version SET status = 'rejected' "
            "WHERE asset_id = %s AND version_no = %s",
            (asset_id, cand["version_no"]),
        )
        await cur.execute(
            "SELECT EXISTS (SELECT 1 FROM private_asset_version "
            "WHERE asset_id = %s AND approved_at IS NOT NULL) AS has_active",
            (asset_id,),
        )
        if not (await cur.fetchone())["has_active"]:
            await cur.execute(
                "UPDATE private_asset SET status = 'rejected', updated_at = NOW() "
                "WHERE asset_id = %s",
                (asset_id,),
            )
        else:
            await cur.execute(
                "UPDATE private_asset SET updated_at = NOW() WHERE asset_id = %s",
                (asset_id,),
            )
        await _event(
            cur,
            asset_id,
            "rejected",
            {"version_no": cand["version_no"], "reason": reason},
            actor,
        )
        return await _fetch(cur, asset_id, cand["version_no"])


async def rollback_asset(
    *,
    asset_id: str,
    owner_id: str,
    to_version_no: int,
    approved_by: str,
    actor: str,
    effective_from: datetime | None,
    effective_to: datetime | None,
    reason: str | None,
) -> dict[str, Any]:
    """Reactivate historical approved content as a new version number."""
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        asset = await _lock_asset(cur, asset_id, owner_id)
        if asset is None:
            return {"error": "not_found"}
        await cur.execute(
            "SELECT * FROM private_asset_version WHERE asset_id = %s "
            "AND version_no = %s AND approved_at IS NOT NULL "
            "AND status IN ('active', 'superseded', 'expired') FOR UPDATE",
            (asset_id, to_version_no),
        )
        target = await cur.fetchone()
        if target is None:
            return {"error": "not_found_target"}
        now = await _now(cur)
        start = effective_from or now
        end = effective_to
        if end is not None and end <= start:
            return {"error": "invalid_window"}
        superseded = await _close_versions(cur, asset_id, start)
        await cur.execute(
            "SELECT COALESCE(MAX(version_no), 0) + 1 AS next "
            "FROM private_asset_version WHERE asset_id = %s",
            (asset_id,),
        )
        next_no = (await cur.fetchone())["next"]
        change_reason = reason or f"rollback to version {to_version_no}"
        await cur.execute(
            """
            INSERT INTO private_asset_version
                (asset_id, version_no, title, body, structured, content_hash,
                 parent_version_no, change_reason, evidence, status, changed_by,
                 approved_by, approved_at, effective_from, effective_to)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s, %s, NOW(), %s, %s)
            """,
            (
                asset_id,
                next_no,
                target["title"],
                target["body"],
                Json(target["structured"]),
                target["content_hash"],
                target["version_no"],
                change_reason,
                Json(target["evidence"]),
                "owner",
                approved_by,
                start,
                end,
            ),
        )
        await cur.execute(
            """
            UPDATE private_asset
            SET status = 'active', current_version_no = %s, title = %s,
                effective_from = %s, effective_to = %s,
                search = to_tsvector('simple', %s), updated_at = NOW()
            WHERE asset_id = %s
            """,
            (
                next_no,
                target["title"],
                start,
                end,
                search_document(target["title"], target["body"]),
                asset_id,
            ),
        )
        await _event(
            cur,
            asset_id,
            "rolled_back",
            {
                "to_version_no": to_version_no,
                "version_no": next_no,
                "superseded_version_nos": superseded,
                "effective_from": start.isoformat(),
                "effective_to": end.isoformat() if end else None,
                "reason": reason,
            },
            actor,
        )
        return await _fetch(cur, asset_id, next_no)


async def search_assets(
    *,
    owner_id: str,
    query: str,
    as_of: datetime,
    status: str = "active",
    kinds: list[str] | None = None,
    scope: dict | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    join, match, order = _search_view(status)
    clauses = ["a.owner_id = %(owner)s", match]
    if status == "active":
        clauses.append("a.status = 'active'")
    params: dict[str, Any] = {
        "owner": owner_id,
        "as_of": as_of,
        "query": query,
        "limit": limit,
    }
    if kinds:
        clauses.append("a.kind = ANY(%(kinds)s)")
        params["kinds"] = kinds
    if scope:
        clauses.append("a.scope @> %(scope)s::jsonb")
        params["scope"] = Json(scope)
    rank = f"ts_rank({_VERSION_TEXT}, {_QUERY})" if status != "active" else f"ts_rank(a.search, {_QUERY})"
    sql = (
        f"SELECT {_COLUMNS}, {rank} AS rank "
        f"FROM private_asset a {join} "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY {order} "
        "LIMIT %(limit)s"
    )
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return [_asset(r) for r in await cur.fetchall()]


async def record_usage(
    *,
    asset_id: str,
    owner_id: str,
    version_no: int | None,
    used_by: str,
    context: dict,
    outcome: dict,
    used_at: datetime | None,
) -> dict[str, Any]:
    """Record usage of an approved version; candidates and rejected versions refuse."""
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        await cur.execute(
            """
            SELECT v.version_no, v.approved_at
            FROM private_asset a
            LEFT JOIN private_asset_version v
              ON v.asset_id = a.asset_id
             AND v.version_no = COALESCE(%s::int, a.current_version_no)
            WHERE a.asset_id = %s AND a.owner_id = %s
            """,
            (version_no, asset_id, owner_id),
        )
        found = await cur.fetchone()
        if found is None or found["version_no"] is None:
            return {"error": "not_found"}
        if found["approved_at"] is None:
            return {"error": "not_approved"}
        await cur.execute(
            """
            INSERT INTO private_asset_usage
                (asset_id, version_no, used_by, context, outcome, used_at)
            VALUES (%s, %s, %s, %s, %s, COALESCE(%s, NOW()))
            RETURNING usage_id, asset_id, version_no, used_by, context, outcome, used_at
            """,
            (
                asset_id,
                found["version_no"],
                used_by,
                Json(context),
                Json(outcome),
                used_at,
            ),
        )
        row = await cur.fetchone()
        return {
            **row,
            "usage_id": int(row["usage_id"]),
            "asset_id": str(row["asset_id"]),
        }

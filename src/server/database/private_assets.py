"""SQL for the owner's private assets: fence, PIT reads, versions, usage and events.

All writes to one asset take a ``FOR UPDATE`` lock on its ``private_asset``
row inside one transaction, so a concurrent approve/reject/rollback on the
same asset serializes (multi-worker safe). Reads at an instant ``as_of`` join
the version whose half-open window ``[effective_from, effective_to)`` covers
it; a version is only ever approved, superseded or rolled back, never edited.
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


_SELECT = """
SELECT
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
FROM private_asset a
JOIN private_asset_version v ON v.asset_id = a.asset_id
"""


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
        _SELECT + "WHERE a.asset_id = %s AND v.version_no = %s",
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


async def _candidate(cur, asset_id: str, version_no: int | None) -> dict[str, Any] | None:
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
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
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
                        asset_id, title, body, Json(structured), content_hash,
                        change_reason, Json(evidence), created_by,
                        effective_from, effective_to,
                    ),
                )
                await _event(
                    cur, asset_id, "proposed",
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
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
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
                        asset_id, next_no, title, body, Json(structured), content_hash,
                        asset["current_version_no"], change_reason, Json(evidence),
                        changed_by, effective_from, effective_to,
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
                    cur, asset_id, "proposed",
                    {"version_no": next_no, "parent_version_no": asset["current_version_no"],
                     "changed_by": changed_by},
                    changed_by,
                )
                return await _fetch(cur, asset_id, next_no)


async def list_assets(
    *,
    owner_id: str,
    as_of: datetime,
    kinds: list[str] | None = None,
    scope: dict | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    clauses = [
        "a.owner_id = %s",
        "a.status = 'active'",
        "v.approved_at IS NOT NULL",
        "v.status IN ('active', 'superseded', 'expired')",
        "v.effective_from IS NOT NULL",
        "v.effective_from <= %s",
        "(v.effective_to IS NULL OR %s < v.effective_to)",
    ]
    params: list[Any] = [owner_id, as_of, as_of]
    if kinds:
        clauses.append("a.kind = ANY(%s)")
        params.append(kinds)
    if scope:
        clauses.append("a.scope @> %s")
        params.append(Json(scope))
    params += [limit, offset]
    sql = (
        _SELECT + "WHERE " + " AND ".join(clauses)
        + " ORDER BY v.effective_from DESC, a.asset_id LIMIT %s OFFSET %s"
    )
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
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
            _SELECT + "WHERE a.asset_id = %s AND a.owner_id = %s "
            "AND v.version_no = a.current_version_no"
        )
        params: tuple = (asset_id, owner_id)
    else:
        sql = (
            _SELECT + "WHERE a.asset_id = %s AND a.owner_id = %s "
            "AND a.status = 'active' AND v.approved_at IS NOT NULL "
            "AND v.status IN ('active', 'superseded', 'expired') "
            "AND v.effective_from IS NOT NULL AND v.effective_from <= %s "
            "AND (v.effective_to IS NULL OR %s < v.effective_to) "
            "ORDER BY v.effective_from DESC LIMIT 1"
        )
        params = (asset_id, owner_id, as_of, as_of)
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            row = await cur.fetchone()
            return _asset(row) if row else None


async def asset_exists(asset_id: str, owner_id: str) -> bool:
    async with get_db_connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT 1 FROM private_asset WHERE asset_id = %s AND owner_id = %s",
                (asset_id, owner_id),
            )
            return await cur.fetchone() is not None


async def list_versions(asset_id: str, owner_id: str) -> list[dict[str, Any]] | None:
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT 1 FROM private_asset WHERE asset_id = %s AND owner_id = %s",
                (asset_id, owner_id),
            )
            if await cur.fetchone() is None:
                return None
            await cur.execute(
                _SELECT + "WHERE a.asset_id = %s AND a.owner_id = %s "
                "ORDER BY v.version_no DESC",
                (asset_id, owner_id),
            )
            return [_version(r) for r in await cur.fetchall()]


async def list_events(asset_id: str, owner_id: str) -> list[dict[str, Any]] | None:
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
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
            return [
                {**r, "event_id": int(r["event_id"])} for r in await cur.fetchall()
            ]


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
    """Promote the candidate into a new active version; the old active becomes superseded."""
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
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
                await cur.execute(
                    """
                    UPDATE private_asset_version
                    SET status = 'superseded',
                        effective_to = CASE
                            WHEN effective_from IS NOT NULL AND %s > effective_from
                                 AND (effective_to IS NULL OR %s < effective_to)
                            THEN %s ELSE effective_to END
                    WHERE asset_id = %s AND status = 'active'
                    RETURNING version_no
                    """,
                    (start, start, start, asset_id),
                )
                superseded = [r["version_no"] for r in await cur.fetchall()]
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
                        asset_id, next_no, cand["title"], cand["body"],
                        Json(cand["structured"]), cand["content_hash"],
                        cand["version_no"], cand["change_reason"], Json(cand["evidence"]),
                        cand["changed_by"], approved_by, start, end,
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
                        next_no, cand["title"], start, end,
                        search_document(cand["title"], cand["body"]), asset_id,
                    ),
                )
                await _event(
                    cur, asset_id, "approved",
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
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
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
                    cur, asset_id, "rejected",
                    {"version_no": cand["version_no"], "reason": reason}, actor,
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
    """Reactivate a historical approved version's content as a new version number."""
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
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
                await cur.execute(
                    """
                    UPDATE private_asset_version
                    SET status = 'superseded',
                        effective_to = CASE
                            WHEN effective_from IS NOT NULL AND %s > effective_from
                                 AND (effective_to IS NULL OR %s < effective_to)
                            THEN %s ELSE effective_to END
                    WHERE asset_id = %s AND status = 'active'
                    RETURNING version_no
                    """,
                    (start, start, start, asset_id),
                )
                superseded = [r["version_no"] for r in await cur.fetchall()]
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
                        asset_id, next_no, target["title"], target["body"],
                        Json(target["structured"]), target["content_hash"],
                        target["version_no"], change_reason, Json(target["evidence"]),
                        "owner", approved_by, start, end,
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
                        next_no, target["title"], start, end,
                        search_document(target["title"], target["body"]), asset_id,
                    ),
                )
                await _event(
                    cur, asset_id, "rolled_back",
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
    kinds: list[str] | None = None,
    scope: dict | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    clauses = [
        "a.owner_id = %s",
        "a.status = 'active'",
        "v.approved_at IS NOT NULL",
        "v.status IN ('active', 'superseded', 'expired')",
        "v.effective_from IS NOT NULL",
        "v.effective_from <= %s",
        "(v.effective_to IS NULL OR %s < v.effective_to)",
        "a.search @@ websearch_to_tsquery('simple', %s)",
    ]
    params: list[Any] = [owner_id, as_of, as_of, query]
    if kinds:
        clauses.append("a.kind = ANY(%s)")
        params.append(kinds)
    if scope:
        clauses.append("a.scope @> %s")
        params.append(Json(scope))
    params += [query, limit]
    sql = (
        _SELECT + "WHERE " + " AND ".join(clauses)
        + " ORDER BY ts_rank(a.search, websearch_to_tsquery('simple', %s)) DESC, "
        "v.effective_from DESC LIMIT %s"
    )
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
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
) -> dict[str, Any] | None:
    sql = """
        WITH chosen AS (
            SELECT a.asset_id, COALESCE(%s::int, a.current_version_no) AS version_no
            FROM private_asset a
            WHERE a.asset_id = %s AND a.owner_id = %s
        )
        INSERT INTO private_asset_usage
            (asset_id, version_no, used_by, context, outcome, used_at)
        SELECT c.asset_id, c.version_no, %s, %s, %s, COALESCE(%s, NOW())
        FROM chosen c
        JOIN private_asset_version v
          ON v.asset_id = c.asset_id AND v.version_no = c.version_no
        RETURNING usage_id, asset_id, version_no, used_by, context, outcome, used_at
    """
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                sql,
                (
                    version_no, asset_id, owner_id, used_by,
                    Json(context), Json(outcome), used_at,
                ),
            )
            row = await cur.fetchone()
            return (
                {**row, "usage_id": int(row["usage_id"]), "asset_id": str(row["asset_id"])}
                if row
                else None
            )

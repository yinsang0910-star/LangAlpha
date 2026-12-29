"""SQL for rotation runs and their per-code items.

Every row is scoped by ``owner_id``; every query filters by it. A run's items
are written once with the run and read ordered by rank (unranked skipped codes
last, by code).
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection

_RUN_COLS = """
    id::text AS id, owner_id, created_at, trigger, config,
    universe_count, ranked_count, status, error
"""
_ITEM_COLS = """
    id::text AS id, run_id::text AS run_id, code, rank, score,
    factors, action, reason
"""


async def create_run(
    owner_id: str,
    *,
    trigger: str,
    config: dict[str, Any],
    universe_count: int,
    ranked_count: int,
    status: str,
    error: str | None,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        async with conn.transaction():
            await cur.execute(
                f"""
                INSERT INTO rotation_run (
                    owner_id, trigger, config, universe_count, ranked_count,
                    status, error
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING {_RUN_COLS}
                """,
                (
                    owner_id,
                    trigger,
                    Json(config),
                    universe_count,
                    ranked_count,
                    status,
                    error,
                ),
            )
            run = await cur.fetchone()
            if items:
                await cur.executemany(
                    """
                    INSERT INTO rotation_run_item (
                        run_id, code, rank, score, factors, action, reason
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            run["id"],
                            item["code"],
                            item.get("rank"),
                            item.get("score"),
                            Json(item.get("factors") or {}),
                            item["action"],
                            item.get("reason") or "",
                        )
                        for item in items
                    ],
                )
        run["items"] = await _items(cur, run["id"])
        return run


async def _items(cur: Any, run_id: str) -> list[dict[str, Any]]:
    await cur.execute(
        f"SELECT {_ITEM_COLS} FROM rotation_run_item WHERE run_id = %s "
        "ORDER BY rank NULLS LAST, code",
        (run_id,),
    )
    return list(await cur.fetchall())


async def list_runs(owner_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_RUN_COLS} FROM rotation_run WHERE owner_id = %s "
            "ORDER BY created_at DESC, id LIMIT %s",
            (owner_id, limit),
        )
        return list(await cur.fetchall())


async def get_run(owner_id: str, run_id: str) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_RUN_COLS} FROM rotation_run WHERE owner_id = %s AND id = %s",
            (owner_id, run_id),
        )
        run = await cur.fetchone()
        if run is None:
            return None
        run["items"] = await _items(cur, run["id"])
        return run


async def run_owner(run_id: str) -> str | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT owner_id FROM rotation_run WHERE id = %s", (run_id,))
        row = await cur.fetchone()
        return row["owner_id"] if row else None

"""SQL for autopilot runs and order intents.

Every query is scoped by ``owner_id``. Order state transitions are guarded
updates on the current state (``state = ANY(from_states)``), so two workers
cannot both claim ``approved -> submitted`` and a submitted order is never
re-submitted. ``idempotency_key`` is written by the caller and equals the
order id.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection

_RUN_COLS = """
    id::text AS id, owner_id, trigger, started_at, finished_at, status,
    summary, error
"""
_ORDER_COLS = """
    id::text AS id, owner_id, run_id::text AS run_id, symbol, market, side,
    qty, dealt_qty, price, order_type, trd_env, account_id, action, state,
    policy_verdict, futu_order_id, error, idempotency_key, created_at,
    updated_at, decided_at, submitted_at, paper_recorded_at, paper_skipped_at
"""
_UPDATABLE = frozenset(
    {
        "state",
        "policy_verdict",
        "futu_order_id",
        "error",
        "decided_at",
        "submitted_at",
        "dealt_qty",
        "paper_recorded_at",
        "paper_skipped_at",
    }
)
_JSON_COLS = frozenset({"policy_verdict"})


async def create_run(owner_id: str, *, trigger: str) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO autopilot_run (owner_id, trigger)
            VALUES (%s, %s)
            RETURNING {_RUN_COLS}
            """,
            (owner_id, trigger),
        )
        return await cur.fetchone()


async def finish_run(
    owner_id: str,
    run_id: str,
    *,
    status: str,
    summary: dict[str, Any],
    error: str | None,
    finished_at: datetime,
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE autopilot_run
            SET status = %s, summary = %s, error = %s, finished_at = %s
            WHERE owner_id = %s AND id = %s
            RETURNING {_RUN_COLS}
            """,
            (status, Json(summary), error, finished_at, owner_id, run_id),
        )
        return await cur.fetchone()


async def list_runs(owner_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_RUN_COLS} FROM autopilot_run WHERE owner_id = %s "
            "ORDER BY started_at DESC, id LIMIT %s",
            (owner_id, limit),
        )
        return list(await cur.fetchall())


async def create_order(
    owner_id: str,
    *,
    order_id: str,
    run_id: str | None,
    symbol: str,
    market: str,
    side: str,
    qty: float,
    price: float | None,
    order_type: str,
    trd_env: str,
    account_id: str,
    action: str,
    state: str,
    idempotency_key: str,
    created_at: datetime,
) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO autopilot_order (
                id, owner_id, run_id, symbol, market, side, qty, price,
                order_type, trd_env, account_id, action, state,
                idempotency_key, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {_ORDER_COLS}
            """,
            (
                order_id,
                owner_id,
                run_id,
                symbol,
                market,
                side,
                qty,
                price,
                order_type,
                trd_env,
                account_id,
                action,
                state,
                idempotency_key,
                created_at,
                created_at,
            ),
        )
        return await cur.fetchone()


async def get_order(owner_id: str, order_id: str) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND id = %s",
            (owner_id, order_id),
        )
        return await cur.fetchone()


async def order_owner(order_id: str) -> str | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT owner_id FROM autopilot_order WHERE id = %s", (order_id,)
        )
        row = await cur.fetchone()
        return row["owner_id"] if row else None


async def blocking_order(
    owner_id: str,
    symbol: str,
    *,
    states: Sequence[str],
    side: str | None = None,
) -> dict[str, Any] | None:
    """Newest order for this owner+symbol in ``states`` (optionally one side)."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND symbol = %s AND state = ANY(%s::text[]) "
            "AND (%s::text IS NULL OR side = %s::text) "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (owner_id, symbol, list(states), side, side),
        )
        return await cur.fetchone()


async def orders_in_states(
    owner_id: str, states: Sequence[str]
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND state = ANY(%s::text[])",
            (owner_id, list(states)),
        )
        return list(await cur.fetchall())


async def filled_orders_unrecorded(owner_id: str) -> list[dict[str, Any]]:
    """Filled orders whose paper-trial write has not happened (or was skipped)."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND state = 'filled' "
            "AND paper_recorded_at IS NULL AND paper_skipped_at IS NULL "
            "ORDER BY updated_at, id",
            (owner_id,),
        )
        return list(await cur.fetchall())


async def list_orders(
    owner_id: str, *, state: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND (%s::text IS NULL OR state = %s::text) "
            "ORDER BY created_at DESC, id LIMIT %s",
            (owner_id, state, state, limit),
        )
        return list(await cur.fetchall())


async def latest_filled_buy_times(owner_id: str) -> dict[str, datetime]:
    """Per symbol, the latest filled BUY order's timestamp for the owner."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT DISTINCT ON (symbol) symbol,
                   COALESCE(updated_at, submitted_at, decided_at, created_at) AS filled_at
            FROM autopilot_order
            WHERE owner_id = %s AND state = 'filled' AND side = 'BUY'
            ORDER BY symbol,
                     COALESCE(updated_at, submitted_at, decided_at, created_at) DESC,
                     id DESC
            """,
            (owner_id,),
        )
        return {
            str(row["symbol"]): row["filled_at"]
            for row in await cur.fetchall()
            if row["filled_at"] is not None
        }


async def update_order(
    owner_id: str,
    order_id: str,
    *,
    from_states: Sequence[str],
    values: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Guarded transition: update only while the row is in ``from_states``.

    Returns the updated row, or None when the state no longer matches or the
    row is not the owner's. ``values`` keys are restricted to fixed columns.
    """
    if not values:
        raise ValueError("values must not be empty")
    unknown = sorted(set(values) - _UPDATABLE)
    if unknown:
        raise ValueError(f"unknown autopilot_order columns: {unknown}")
    assignments = []
    params: list[Any] = []
    for column in sorted(values):
        assignments.append(f"{column} = %s")
        params.append(Json(values[column]) if column in _JSON_COLS else values[column])
    params.extend([owner_id, order_id, list(from_states)])
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE autopilot_order
            SET {", ".join(assignments)}, updated_at = NOW()
            WHERE owner_id = %s AND id = %s AND state = ANY(%s::text[])
            RETURNING {_ORDER_COLS}
            """,
            params,
        )
        return await cur.fetchone()

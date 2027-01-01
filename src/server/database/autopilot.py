"""SQL for autopilot runs and order intents.

Every query is scoped by ``owner_id``. Order state transitions are guarded
updates on the current state (``state = ANY(from_states)``), so two workers
cannot both claim ``approved -> submitted`` and a submitted order is never
re-submitted. ``idempotency_key`` is written by the caller and equals the
order id.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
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
    updated_at, decided_at, submitted_at, paper_recorded_at, paper_skipped_at,
    filled_at, reconciled_at, broker_updated_at, dealt_avg_price, actual_fee,
    paper_trial_id::text AS paper_trial_id, paper_recorded_qty, paper_recorded_value,
    paper_recorded_fees, multiplier, risk_basis, reprice_pending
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
        "price",
        "filled_at",
        "reconciled_at",
        "broker_updated_at",
        "dealt_avg_price",
        "actual_fee",
        "paper_trial_id",
        "paper_recorded_qty",
        "paper_recorded_value",
        "paper_recorded_fees",
        "reprice_pending",
        "multiplier",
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
    paper_trial_id: str | None = None,
    multiplier: float = 1,
    risk_basis: dict | None = None,
) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO autopilot_order (
                id, owner_id, run_id, symbol, market, side, qty, price,
                order_type, trd_env, account_id, action, state,
                idempotency_key, created_at, updated_at, paper_trial_id, multiplier, risk_basis
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                paper_trial_id,
                multiplier,
                Json(risk_basis),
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
    account_id: str,
    trd_env: str,
    side: str | None = None,
) -> dict[str, Any] | None:
    """Newest order for this owner+symbol in ``states`` (optionally one side)."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND account_id = %s AND trd_env = %s AND symbol = %s AND state = ANY(%s::text[]) "
            "AND (%s::text IS NULL OR side = %s::text) "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (owner_id, account_id, trd_env, symbol, list(states), side, side),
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


async def reprice_orders(owner_id, account_id, trd_env):
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""SELECT {_ORDER_COLS} FROM autopilot_order
            WHERE owner_id=%s AND account_id=%s AND trd_env=%s AND side='SELL'
              AND futu_order_id IS NOT NULL AND (state='submitted' OR (state IN ('cancelled','filled') AND reprice_pending))
            ORDER BY created_at, id""",
            (owner_id, account_id, trd_env),
        )
        return await cur.fetchall()


async def filled_orders_unrecorded(owner_id: str) -> list[dict[str, Any]]:
    """Retry only persisted, unmirrored cumulative fill increments."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order "
            "WHERE owner_id = %s AND trd_env = 'SIMULATE' AND dealt_qty > paper_recorded_qty "
            "AND paper_skipped_at IS NULL ORDER BY filled_at, created_at, id",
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


async def latest_filled_buy_times(
    owner_id: str, account_id: str, trd_env: str
) -> dict[str, datetime]:
    """Per symbol, the latest filled BUY order's timestamp for the owner."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT symbol, MAX(filled_at) AS filled_at FROM autopilot_order
            WHERE owner_id = %s AND account_id = %s AND trd_env = %s
              AND side = 'BUY' AND dealt_qty > 0 AND filled_at IS NOT NULL
            GROUP BY symbol
            """,
            (owner_id, account_id, trd_env),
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
    conn=None,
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
    guard = ""
    if "dealt_qty" in values:
        guard = " AND dealt_qty <= %s AND (broker_updated_at IS NULL OR broker_updated_at <= %s OR dealt_qty < %s OR %s)"
        params.extend(
            [
                values["dealt_qty"],
                values.get("broker_updated_at"),
                values["dealt_qty"],
                values.get("state") in ("filled", "cancelled", "failed"),
            ]
        )
    async with (
        get_db_connection(conn) as conn,
        conn.cursor(row_factory=dict_row) as cur,
    ):
        await cur.execute(
            f"""
            UPDATE autopilot_order
            SET {", ".join(assignments)}, updated_at = NOW()
            WHERE owner_id = %s AND id = %s AND state = ANY(%s::text[]){guard}
            RETURNING {_ORDER_COLS}
            """,
            params,
        )
        return await cur.fetchone()


@asynccontextmanager
async def paper_transaction(owner_id, order):
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        # Serialize FIFO allocation and find-or-create of the account's trial across workers.
        await cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"paper:{owner_id}:{order['account_id']}",),
        )
        await cur.execute(
            f"SELECT {_ORDER_COLS} FROM autopilot_order WHERE owner_id = %s AND id = %s FOR UPDATE",
            (owner_id, order["id"]),
        )
        yield conn, await cur.fetchone()

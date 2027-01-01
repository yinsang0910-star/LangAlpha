"""SQL for the strategy trial ledger: families, trials and validation runs.

Every row is scoped by ``owner_id``; every query filters by it. A trial belongs
to one family (for whole-family overfit statistics) and has append-only runs.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection

_TRIAL_COLS = """
    id::text AS id, owner_id, name, template, params, symbols,
    start_date, end_date, initial_capital, fee_config, slippage_bps,
    impact_bps, benchmark, state, family_id::text AS family_id,
    created_at, updated_at
"""
_RUN_COLS = """
    id::text AS id, trial_id::text AS trial_id, owner_id, run_no, status,
    metrics, layers, verdict, error, created_at, finished_at
"""


async def get_or_create_family(owner_id: str, family_key: str) -> str:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO trial_family (owner_id, family_key)
            VALUES (%s, %s)
            ON CONFLICT (owner_id, family_key)
            DO UPDATE SET family_key = EXCLUDED.family_key
            RETURNING id::text AS id
            """,
            (owner_id, family_key),
        )
        return (await cur.fetchone())["id"]


async def create_trial(
    owner_id: str,
    *,
    name: str,
    template: str,
    params: dict[str, Any],
    symbols: list[str],
    start_date: date,
    end_date: date,
    initial_capital: float,
    fee_config: dict[str, Any],
    slippage_bps: float,
    impact_bps: float,
    benchmark: str | None,
    family_id: str,
) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO strategy_trial (
                owner_id, name, template, params, symbols, start_date, end_date,
                initial_capital, fee_config, slippage_bps, impact_bps,
                benchmark, family_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {_TRIAL_COLS}
            """,
            (
                owner_id,
                name,
                template,
                Json(params),
                Json(symbols),
                start_date,
                end_date,
                initial_capital,
                Json(fee_config),
                slippage_bps,
                impact_bps,
                benchmark,
                family_id,
            ),
        )
        return await cur.fetchone()


async def get_trial(owner_id: str, trial_id: str) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM strategy_trial WHERE owner_id = %s AND id = %s",
            (owner_id, trial_id),
        )
        return await cur.fetchone()


async def trial_owner(trial_id: str) -> str | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT owner_id FROM strategy_trial WHERE id = %s", (trial_id,)
        )
        row = await cur.fetchone()
        return row["owner_id"] if row else None


async def list_trials(
    owner_id: str, *, state: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM strategy_trial "
            "WHERE owner_id = %s AND (%s::text IS NULL OR state = %s::text) "
            "ORDER BY created_at DESC, id LIMIT %s",
            (owner_id, state, state, limit),
        )
        return list(await cur.fetchall())


async def list_runs(owner_id: str, trial_id: str) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_RUN_COLS} FROM strategy_trial_run "
            "WHERE owner_id = %s AND trial_id = %s ORDER BY run_no DESC",
            (owner_id, trial_id),
        )
        return list(await cur.fetchall())


async def start_run(owner_id: str, trial_id: str) -> dict[str, Any]:
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        # Serialize run numbers on the parent without holding the lock during computation.
        await cur.execute(
            "SELECT state FROM strategy_trial WHERE owner_id=%s AND id=%s FOR UPDATE",
            (owner_id, trial_id),
        )
        trial = await cur.fetchone()
        if not trial:
            raise ValueError("trial not found")
        if trial["state"] in ("draft", "validated"):
            await cur.execute(
                "UPDATE strategy_trial SET state='backtesting', updated_at=now() WHERE owner_id=%s AND id=%s",
                (owner_id, trial_id),
            )
        await cur.execute(
            f"""
            INSERT INTO strategy_trial_run (trial_id, owner_id, run_no)
            SELECT %s, %s, COALESCE(MAX(run_no), 0) + 1
            FROM strategy_trial_run WHERE trial_id = %s
            RETURNING {_RUN_COLS}
            """,
            (trial_id, owner_id, trial_id),
        )
        return await cur.fetchone()


async def finish_run(
    owner_id: str,
    run_id: str,
    *,
    status: str,
    metrics: dict[str, Any],
    layers: dict[str, Any],
    verdict: dict[str, Any],
    error: str | None,
    finished_at: datetime,
) -> dict[str, Any]:
    async with (
        get_db_connection() as conn,
        conn.transaction(),
        conn.cursor(row_factory=dict_row) as cur,
    ):
        await cur.execute(
            """SELECT t.id FROM strategy_trial t JOIN strategy_trial_run r ON t.id=r.trial_id
                             WHERE t.owner_id=%s AND r.owner_id=%s AND r.id=%s FOR UPDATE OF t""",
            (owner_id, owner_id, run_id),
        )
        await cur.execute(
            f"""
            UPDATE strategy_trial_run
            SET status = %s, metrics = %s, layers = %s, verdict = %s,
                error = %s, finished_at = %s
            WHERE owner_id = %s AND id = %s AND status='running'
            RETURNING {_RUN_COLS}
            """,
            (
                status,
                Json(metrics),
                Json(layers),
                Json(verdict),
                error,
                finished_at,
                owner_id,
                run_id,
            ),
        )
        row = await cur.fetchone()
        if not row:
            raise ValueError("run missing or already settled")
        if status == "completed" and verdict.get("passed"):
            await cur.execute(
                """UPDATE strategy_trial SET state='validated', updated_at=%s
                WHERE owner_id=%s AND id=%s AND state='backtesting' AND NOT EXISTS
                (SELECT 1 FROM strategy_trial_run WHERE trial_id=%s AND run_no>%s)""",
                (
                    finished_at,
                    owner_id,
                    row["trial_id"],
                    row["trial_id"],
                    row["run_no"],
                ),
            )
        return row


async def list_family_series(
    family_id: str, *, as_of: datetime
) -> list[dict[str, Any]]:
    """Dated net series only. Legacy trade arrays cannot establish common days."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """SELECT r.metrics->>'version' AS version, r.metrics->'daily_returns' AS daily
            FROM strategy_trial_run r JOIN strategy_trial t ON t.id=r.trial_id AND t.owner_id=r.owner_id
            WHERE t.family_id=%s AND r.status='completed'
            AND (r.metrics->>'decision_time')::timestamptz <= %s
            AND jsonb_typeof(r.metrics->'daily_returns')='object'
            ORDER BY r.created_at, r.run_no""",
            (family_id, as_of),
        )
        return list(await cur.fetchall())

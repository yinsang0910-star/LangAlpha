"""SQL for the broker account ledger: accounts, snapshots, positions, orders,
sync runs and reconciliation findings.

Every row is scoped by ``owner_id``. Snapshots, positions and findings are
append-only (positions keyed by ``(snapshot_id, code)``); accounts and orders
upsert on their natural keys so a re-sync updates rather than duplicates them.
One account's snapshot bundle is written in one transaction.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection
from src.server.database.session_lock import try_own_session_lock


def _json(value: Any) -> Json:
    return Json(value)


def sync_lock(owner_id: str):
    """One sync pass per owner at a time; a second gets ``False``.

    Session-level advisory lock on a dedicated session (the holder makes slow
    OpenD calls while still reading and writing through the pool). The lock dies
    with the session, so a crashed process never leaves it held.
    """
    return try_own_session_lock(f"ledger:sync:{owner_id}")


async def recover_orphaned_runs(owner_id: str, *, at: datetime) -> int:
    """Mark this owner's ``running`` runs as failed before starting a new one.

    Only called while holding ``sync_lock``, so no live pass can own such a
    row: one left ``running`` is a pass whose process ended without finishing.
    """
    error = Json(
        [
            {
                "acc_id": None,
                "trd_env": None,
                "scope": "sync",
                "code": "orphaned",
                "message": "previous sync ended without finishing",
            }
        ]
    )
    async with get_db_connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE ledger_sync_run
            SET finished_at = %s, status = 'failed',
                errors = errors || %s::jsonb
            WHERE owner_id = %s AND status = 'running'
            """,
            (at, error, owner_id),
        )
        return cur.rowcount


async def start_sync_run(owner_id: str, started_at: datetime) -> int:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "INSERT INTO ledger_sync_run (owner_id, started_at) "
            "VALUES (%s, %s) RETURNING run_id",
            (owner_id, started_at),
        )
        return (await cur.fetchone())["run_id"]


async def finish_sync_run(
    owner_id: str,
    run_id: int,
    *,
    finished_at: datetime,
    status: str,
    accounts: list[dict[str, Any]],
    counts: dict[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    async with get_db_connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "UPDATE ledger_sync_run SET finished_at = %s, status = %s, "
            "accounts = %s, counts = %s, errors = %s "
            "WHERE run_id = %s AND owner_id = %s",
            (
                finished_at,
                status,
                _json(accounts),
                _json(counts),
                _json(errors),
                run_id,
                owner_id,
            ),
        )


async def upsert_accounts(
    owner_id: str, accounts: list[dict[str, Any]], seen_at: datetime
) -> None:
    if not accounts:
        return
    async with get_db_connection() as conn, conn.cursor() as cur:
        for a in accounts:
            await cur.execute(
                """
                INSERT INTO broker_account
                    (owner_id, acc_id, trd_env, acc_type, markets, sim_acc_type,
                     raw, first_seen, last_seen)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (owner_id, acc_id, trd_env) DO UPDATE SET
                    acc_type = EXCLUDED.acc_type,
                    markets = EXCLUDED.markets,
                    sim_acc_type = EXCLUDED.sim_acc_type,
                    raw = EXCLUDED.raw,
                    last_seen = EXCLUDED.last_seen
                """,
                (
                    owner_id,
                    a["acc_id"],
                    a["trd_env"],
                    a.get("acc_type"),
                    a.get("markets") or [],
                    a.get("sim_acc_type"),
                    _json(a.get("raw") or {}),
                    seen_at,
                    seen_at,
                ),
            )


async def latest_snapshot(
    owner_id: str, acc_id: int, trd_env: str | None = None
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT snapshot_id, owner_id, run_id, acc_id, trd_env, observed_at,
                   cash, total_assets, market_val, currency, raw
            FROM broker_snapshot
            WHERE owner_id = %s AND acc_id = %s
              AND (%s::text IS NULL OR trd_env = %s)
            ORDER BY observed_at DESC, snapshot_id DESC
            LIMIT 1
            """,
            (owner_id, acc_id, trd_env, trd_env),
        )
        return await cur.fetchone()


async def account_belongs_to_other_owner(
    owner_id: str, acc_id: int, trd_env: str | None = None
) -> bool:
    """Whether ``acc_id`` is recorded by another owner and not by this one.

    The other-owner check ignores ``trd_env`` so a mismatched environment is
    still forbidden rather than looking like an unknown (404) account.
    """
    async with get_db_connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT EXISTS(
                SELECT 1 FROM broker_account
                WHERE acc_id = %s AND owner_id <> %s
            ) AND NOT EXISTS(
                SELECT 1 FROM broker_account
                WHERE acc_id = %s
                  AND (%s::text IS NULL OR trd_env = %s)
                  AND owner_id = %s
            )
            """,
            (
                acc_id,
                owner_id,
                acc_id,
                trd_env,
                trd_env,
                owner_id,
            ),
        )
        row = await cur.fetchone()
        return bool(row and row[0])


async def snapshot_equity_series(
    owner_id: str, acc_id: int, trd_env: str | None = None, *, limit: int | None = None
) -> list[dict[str, Any]]:
    """Recorded ``total_assets`` points (oldest first) for drawdown tracking."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT observed_at AS date, total_assets AS equity
            FROM broker_snapshot
            WHERE owner_id = %s AND acc_id = %s
              AND (%s::text IS NULL OR trd_env = %s)
              AND total_assets IS NOT NULL
            ORDER BY observed_at DESC, snapshot_id DESC
            LIMIT %s
            """,
            (owner_id, acc_id, trd_env, trd_env, limit),
        )
        rows = await cur.fetchall()
    return list(reversed(rows))


async def list_snapshot_positions(
    owner_id: str, snapshot_id: int
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT position_id, snapshot_id, owner_id, acc_id, trd_env, code,
                   qty, can_sell_qty, cost_price, market_val, nominal_price,
                   currency, as_of, raw
            FROM broker_position
            WHERE owner_id = %s AND snapshot_id = %s
            ORDER BY code
            """,
            (owner_id, snapshot_id),
        )
        return await cur.fetchall()


async def previous_order_fills(
    owner_id: str, acc_id: int, trd_env: str
) -> dict[str, Decimal]:
    """Filled quantity already stored per order, before this sync overwrites it."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT order_id, filled_qty FROM broker_order "
            "WHERE owner_id = %s AND acc_id = %s AND trd_env = %s",
            (owner_id, acc_id, trd_env),
        )
        rows = await cur.fetchall()
    return {str(r["order_id"]): Decimal(r["filled_qty"] or 0) for r in rows}


async def record_account_sync(
    *,
    owner_id: str,
    run_id: int,
    acc_id: int,
    trd_env: str,
    observed_at: datetime,
    funds: dict[str, Any],
    positions: list[dict[str, Any]],
    orders: list[dict[str, Any]],
    findings: list[dict[str, Any]],
) -> dict[str, int]:
    """Write one account's snapshot bundle in one transaction."""
    async with get_db_connection() as conn:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    INSERT INTO broker_snapshot
                        (owner_id, run_id, acc_id, trd_env, observed_at, cash,
                         total_assets, market_val, currency, raw)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING snapshot_id
                    """,
                    (
                        owner_id,
                        run_id,
                        acc_id,
                        trd_env,
                        observed_at,
                        funds.get("cash"),
                        funds.get("total_assets"),
                        funds.get("market_val"),
                        funds.get("currency"),
                        _json(funds.get("raw") or {}),
                    ),
                )
                snapshot_id = (await cur.fetchone())["snapshot_id"]
                for p in positions:
                    await cur.execute(
                        """
                        INSERT INTO broker_position
                            (snapshot_id, owner_id, acc_id, trd_env, code, qty,
                             can_sell_qty, cost_price, market_val,
                             nominal_price, currency, as_of, raw)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (snapshot_id, code) DO UPDATE SET
                            qty = EXCLUDED.qty,
                            can_sell_qty = EXCLUDED.can_sell_qty,
                            cost_price = EXCLUDED.cost_price,
                            market_val = EXCLUDED.market_val,
                            nominal_price = EXCLUDED.nominal_price,
                            currency = EXCLUDED.currency,
                            as_of = EXCLUDED.as_of,
                            raw = EXCLUDED.raw
                        """,
                        (
                            snapshot_id,
                            owner_id,
                            acc_id,
                            trd_env,
                            p["code"],
                            p.get("qty", Decimal("0")),
                            p.get("can_sell_qty"),
                            p.get("cost_price"),
                            p.get("market_val"),
                            p.get("nominal_price"),
                            p.get("currency"),
                            p.get("as_of", observed_at),
                            _json(p.get("raw") or {}),
                        ),
                    )
                for o in orders:
                    await cur.execute(
                        """
                        INSERT INTO broker_order
                            (owner_id, acc_id, trd_env, order_id, code, side,
                             order_type, qty, price, status, filled_qty,
                             avg_price, created_at, updated_at, remark,
                             idempotency_key, raw, last_seen_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (owner_id, acc_id, trd_env, order_id) DO UPDATE SET
                            code = EXCLUDED.code,
                            side = EXCLUDED.side,
                            order_type = EXCLUDED.order_type,
                            qty = EXCLUDED.qty,
                            price = EXCLUDED.price,
                            status = CASE WHEN broker_order.status IN
                                ('FILLED_ALL','CANCELLED_ALL','CANCELLED_PART','FAILED','DELETED','DISABLED','TIMEOUT')
                                AND (COALESCE(EXCLUDED.status,'') NOT IN
                                    ('FILLED_ALL','CANCELLED_ALL','CANCELLED_PART','FAILED','DELETED','DISABLED','TIMEOUT')
                                    OR broker_order.updated_at > EXCLUDED.updated_at
                                    OR broker_order.status = 'FILLED_ALL')
                                THEN broker_order.status ELSE EXCLUDED.status END,
                            filled_qty = GREATEST(broker_order.filled_qty, EXCLUDED.filled_qty),
                            avg_price = CASE WHEN broker_order.filled_qty > COALESCE(EXCLUDED.filled_qty,0)
                                THEN broker_order.avg_price ELSE COALESCE(EXCLUDED.avg_price, broker_order.avg_price) END,
                            created_at = COALESCE(EXCLUDED.created_at, broker_order.created_at),
                            updated_at = GREATEST(broker_order.updated_at, EXCLUDED.updated_at),
                            remark = COALESCE(EXCLUDED.remark, broker_order.remark),
                            idempotency_key = COALESCE(EXCLUDED.idempotency_key, broker_order.idempotency_key),
                            raw = EXCLUDED.raw,
                            last_seen_at = EXCLUDED.last_seen_at
                        WHERE broker_order.updated_at IS NULL OR EXCLUDED.updated_at >= broker_order.updated_at
                            OR EXCLUDED.filled_qty > COALESCE(broker_order.filled_qty,0)
                            OR (EXCLUDED.status IN ('FILLED_ALL','CANCELLED_ALL','CANCELLED_PART','FAILED','DELETED','DISABLED','TIMEOUT')
                                AND COALESCE(broker_order.status,'') NOT IN
                                ('FILLED_ALL','CANCELLED_ALL','CANCELLED_PART','FAILED','DELETED','DISABLED','TIMEOUT'))
                        """,
                        (
                            owner_id,
                            acc_id,
                            trd_env,
                            o["order_id"],
                            o.get("code"),
                            o.get("side"),
                            o.get("order_type"),
                            o.get("qty"),
                            o.get("price"),
                            o.get("status"),
                            o.get("filled_qty"),
                            o.get("avg_price"),
                            o.get("created_at"),
                            o.get("updated_at"),
                            o.get("remark"),
                            o.get("idempotency_key"),
                            _json(o.get("raw") or {}),
                            o.get("last_seen_at", observed_at),
                        ),
                    )
                for f in findings:
                    await cur.execute(
                        """
                        INSERT INTO recon_finding
                            (owner_id, run_id, acc_id, trd_env, kind, severity,
                             detail, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            owner_id,
                            run_id,
                            acc_id,
                            trd_env,
                            f["kind"],
                            f["severity"],
                            _json(f.get("detail") or {}),
                            f.get("created_at", observed_at),
                        ),
                    )
    return {
        "snapshot_id": snapshot_id,
        "positions": len(positions),
        "orders": len(orders),
        "findings": len(findings),
    }


async def list_accounts(owner_id: str) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT acc_id, trd_env, acc_type, markets, sim_acc_type, raw,
                   first_seen, last_seen
            FROM broker_account
            WHERE owner_id = %s
            ORDER BY trd_env, acc_id
            """,
            (owner_id,),
        )
        return await cur.fetchall()


async def list_orders(
    owner_id: str,
    acc_id: int,
    trd_env: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT acc_id, trd_env, order_id, code, side, order_type, qty,
                   price, status, filled_qty, avg_price, created_at,
                   updated_at, remark, idempotency_key, raw, last_seen_at
            FROM broker_order
            WHERE owner_id = %s AND acc_id = %s
              AND (%s::text IS NULL OR trd_env = %s)
            ORDER BY COALESCE(updated_at, created_at) DESC NULLS LAST,
                     order_id DESC
            LIMIT %s
            """,
            (owner_id, acc_id, trd_env, trd_env, limit),
        )
        return await cur.fetchall()


async def list_sync_runs(owner_id: str, limit: int = 20) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT run_id, started_at, finished_at, status, accounts,
                   counts, errors
            FROM ledger_sync_run
            WHERE owner_id = %s
            ORDER BY started_at DESC, run_id DESC
            LIMIT %s
            """,
            (owner_id, limit),
        )
        return await cur.fetchall()


async def list_findings(
    owner_id: str,
    *,
    run_id: int | None = None,
    acc_id: int | None = None,
    trd_env: str | None = None,
    kind: str | None = None,
    severity: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT finding_id, run_id, acc_id, trd_env, kind, severity,
                   detail, created_at
            FROM recon_finding
            WHERE owner_id = %s
              AND (%s::bigint IS NULL OR run_id = %s)
              AND (%s::bigint IS NULL OR acc_id = %s)
              AND (%s::text IS NULL OR trd_env = %s)
              AND (%s::text IS NULL OR kind = %s)
              AND (%s::text IS NULL OR severity = %s)
            ORDER BY created_at DESC, finding_id DESC
            LIMIT %s
            """,
            (
                owner_id,
                run_id,
                run_id,
                acc_id,
                acc_id,
                trd_env,
                trd_env,
                kind,
                kind,
                severity,
                severity,
                limit,
            ),
        )
        return await cur.fetchall()

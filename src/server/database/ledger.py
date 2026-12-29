"""SQL for the broker account ledger: accounts, snapshots, positions, orders,
sync runs and reconciliation findings.

Snapshots, positions and findings are append-only (positions keyed by
``(snapshot_id, code)``); accounts and orders upsert on their natural keys so a
re-sync updates rather than duplicates them. One account's snapshot bundle is
written in one transaction.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection


def _json(value: Any) -> Json:
    return Json(value)


async def start_sync_run(started_at: datetime) -> int:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "INSERT INTO ledger_sync_run (started_at) VALUES (%s) RETURNING run_id",
            (started_at,),
        )
        return (await cur.fetchone())["run_id"]


async def finish_sync_run(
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
            "accounts = %s, counts = %s, errors = %s WHERE run_id = %s",
            (
                finished_at,
                status,
                _json(accounts),
                _json(counts),
                _json(errors),
                run_id,
            ),
        )


async def upsert_accounts(accounts: list[dict[str, Any]], seen_at: datetime) -> None:
    if not accounts:
        return
    async with get_db_connection() as conn, conn.cursor() as cur:
        for a in accounts:
            await cur.execute(
                """
                INSERT INTO broker_account
                    (acc_id, trd_env, acc_type, markets, sim_acc_type, raw,
                     first_seen, last_seen)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (acc_id, trd_env) DO UPDATE SET
                    acc_type = EXCLUDED.acc_type,
                    markets = EXCLUDED.markets,
                    sim_acc_type = EXCLUDED.sim_acc_type,
                    raw = EXCLUDED.raw,
                    last_seen = EXCLUDED.last_seen
                """,
                (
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
    acc_id: int, trd_env: str | None = None
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT snapshot_id, run_id, acc_id, trd_env, observed_at,
                   cash, total_assets, market_val, currency, raw
            FROM broker_snapshot
            WHERE acc_id = %s AND (%s::text IS NULL OR trd_env = %s)
            ORDER BY observed_at DESC, snapshot_id DESC
            LIMIT 1
            """,
            (acc_id, trd_env, trd_env),
        )
        return await cur.fetchone()


async def list_snapshot_positions(snapshot_id: int) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT position_id, snapshot_id, acc_id, trd_env, code, qty,
                   can_sell_qty, cost_price, market_val, nominal_price,
                   currency, as_of, raw
            FROM broker_position
            WHERE snapshot_id = %s
            ORDER BY code
            """,
            (snapshot_id,),
        )
        return await cur.fetchall()


async def record_account_sync(
    *,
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
                        (run_id, acc_id, trd_env, observed_at, cash,
                         total_assets, market_val, currency, raw)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING snapshot_id
                    """,
                    (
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
                            (snapshot_id, acc_id, trd_env, code, qty,
                             can_sell_qty, cost_price, market_val,
                             nominal_price, currency, as_of, raw)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                            (acc_id, trd_env, order_id, code, side, order_type,
                             qty, price, status, filled_qty, avg_price,
                             created_at, updated_at, remark, idempotency_key,
                             raw, last_seen_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (acc_id, trd_env, order_id) DO UPDATE SET
                            code = EXCLUDED.code,
                            side = EXCLUDED.side,
                            order_type = EXCLUDED.order_type,
                            qty = EXCLUDED.qty,
                            price = EXCLUDED.price,
                            status = EXCLUDED.status,
                            filled_qty = EXCLUDED.filled_qty,
                            avg_price = EXCLUDED.avg_price,
                            created_at = EXCLUDED.created_at,
                            updated_at = EXCLUDED.updated_at,
                            remark = EXCLUDED.remark,
                            idempotency_key = EXCLUDED.idempotency_key,
                            raw = EXCLUDED.raw,
                            last_seen_at = EXCLUDED.last_seen_at
                        """,
                        (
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
                            (run_id, acc_id, trd_env, kind, severity, detail,
                             created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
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


async def list_accounts() -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT acc_id, trd_env, acc_type, markets, sim_acc_type, raw,
                   first_seen, last_seen
            FROM broker_account
            ORDER BY trd_env, acc_id
            """
        )
        return await cur.fetchall()


async def list_orders(
    acc_id: int, trd_env: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT acc_id, trd_env, order_id, code, side, order_type, qty,
                   price, status, filled_qty, avg_price, created_at,
                   updated_at, remark, idempotency_key, raw, last_seen_at
            FROM broker_order
            WHERE acc_id = %s AND (%s::text IS NULL OR trd_env = %s)
            ORDER BY COALESCE(updated_at, created_at) DESC NULLS LAST,
                     order_id DESC
            LIMIT %s
            """,
            (acc_id, trd_env, trd_env, limit),
        )
        return await cur.fetchall()


async def list_sync_runs(limit: int = 20) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT run_id, started_at, finished_at, status, accounts,
                   counts, errors
            FROM ledger_sync_run
            ORDER BY started_at DESC, run_id DESC
            LIMIT %s
            """,
            (limit,),
        )
        return await cur.fetchall()


async def list_findings(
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
            WHERE (%s::bigint IS NULL OR run_id = %s)
              AND (%s::bigint IS NULL OR acc_id = %s)
              AND (%s::text IS NULL OR trd_env = %s)
              AND (%s::text IS NULL OR kind = %s)
              AND (%s::text IS NULL OR severity = %s)
            ORDER BY created_at DESC, finding_id DESC
            LIMIT %s
            """,
            (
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

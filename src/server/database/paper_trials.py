"""SQL for the paper trial ledger: trials, positions and closed trades.

Every query is scoped by ``paper_trial.owner_id``; positions and trades are
only reachable through a trial the owner owns. A close updates the open
position and appends one ``paper_trade`` row in one transaction. The position
keeps its opening fees; the trade's ``fees`` is the opening + closing total.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Json

from src.server.database.pool import get_db_connection

_TRIAL_COLS = """
    id::text AS id, owner_id, strategy_trial_id::text AS strategy_trial_id,
    name, template, params, symbols, account_id, state,
    started_at, ended_at, created_at, updated_at
"""
_POSITION_COLS = """
    id::text AS id, paper_trial_id::text AS paper_trial_id, symbol, market,
    side, qty, entry_price, entry_time, stop_price, new_risk, status,
    exit_price, exit_time, fees, fee_source, net_return, updated_at
"""
_TRADE_COLS = """
    id::text AS id, paper_trial_id::text AS paper_trial_id, symbol, market,
    side, qty, entry_price, exit_price, entry_time, exit_time, fees,
    net_return, holding_days, note, fee_source
"""
_POSITION_COLS_P = """
    p.id::text AS id, p.paper_trial_id::text AS paper_trial_id, p.symbol,
    p.market, p.side, p.qty, p.entry_price, p.entry_time, p.stop_price,
    p.new_risk, p.status, p.exit_price, p.exit_time, p.fees, p.fee_source,
    p.net_return, p.updated_at
"""
_TRADE_COLS_P = """
    p.id::text AS id, p.paper_trial_id::text AS paper_trial_id, p.symbol,
    p.market, p.side, p.qty, p.entry_price, p.exit_price, p.entry_time,
    p.exit_time, p.fees, p.fee_source, p.net_return, p.holding_days, p.note
"""


async def create_trial(
    owner_id: str,
    *,
    name: str,
    template: str,
    params: dict[str, Any],
    symbols: list[str],
    account_id: str | None,
    strategy_trial_id: str | None,
    started_at: datetime,
) -> dict[str, Any]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO paper_trial (
                owner_id, strategy_trial_id, name, template, params, symbols,
                account_id, started_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {_TRIAL_COLS}
            """,
            (
                owner_id,
                strategy_trial_id,
                name,
                template,
                Json(params),
                Json(symbols),
                account_id,
                started_at,
                started_at,
                started_at,
            ),
        )
        return await cur.fetchone()


async def get_trial(owner_id: str, trial_id: str) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM paper_trial "
            "WHERE owner_id = %s AND id = %s",
            (owner_id, trial_id),
        )
        return await cur.fetchone()


async def trial_owner(trial_id: str) -> str | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT owner_id FROM paper_trial WHERE id = %s", (trial_id,)
        )
        row = await cur.fetchone()
        return row["owner_id"] if row else None


async def list_trials(
    owner_id: str, *, state: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM paper_trial "
            "WHERE owner_id = %s AND (%s::text IS NULL OR state = %s::text) "
            "ORDER BY created_at DESC, id LIMIT %s",
            (owner_id, state, state, limit),
        )
        return list(await cur.fetchall())


async def latest_trial_by_template(
    owner_id: str, template: str, *, state: str | None = None
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM paper_trial "
            "WHERE owner_id = %s AND template = %s "
            "AND (%s::text IS NULL OR state = %s::text) "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (owner_id, template, state, state),
        )
        return await cur.fetchone()


async def set_state(
    owner_id: str,
    trial_id: str,
    state: str,
    *,
    at: datetime,
    ended_at: datetime | None,
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE paper_trial
            SET state = %s, ended_at = %s, updated_at = %s
            WHERE owner_id = %s AND id = %s
            RETURNING {_TRIAL_COLS}
            """,
            (state, ended_at, at, owner_id, trial_id),
        )
        return await cur.fetchone()


async def strategy_trial_owner(strategy_trial_id: str) -> str | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT owner_id FROM strategy_trial WHERE id = %s",
            (strategy_trial_id,),
        )
        row = await cur.fetchone()
        return row["owner_id"] if row else None


async def create_position(
    owner_id: str,
    trial_id: str,
    *,
    symbol: str,
    market: str,
    side: str,
    qty: float,
    entry_price: float,
    entry_time: datetime,
    stop_price: float | None,
    new_risk: float | None,
    fees: float,
    fee_source: str | None = None,
    at: datetime,
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO paper_position (
                paper_trial_id, symbol, market, side, qty, entry_price,
                entry_time, stop_price, new_risk, fees, fee_source, updated_at
            )
            SELECT t.id, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            FROM paper_trial t
            WHERE t.id = %s AND t.owner_id = %s
            RETURNING {_POSITION_COLS}
            """,
            (
                symbol,
                market,
                side,
                qty,
                entry_price,
                entry_time,
                stop_price,
                new_risk,
                fees,
                fee_source,
                at,
                trial_id,
                owner_id,
            ),
        )
        return await cur.fetchone()


async def get_position(
    owner_id: str, trial_id: str, position_id: str
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_POSITION_COLS_P}
            FROM paper_position p
            JOIN paper_trial t ON t.id = p.paper_trial_id
            WHERE t.owner_id = %s AND p.paper_trial_id = %s AND p.id = %s
            """,
            (owner_id, trial_id, position_id),
        )
        return await cur.fetchone()


async def list_positions(
    owner_id: str, trial_id: str, *, status: str | None = None
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_POSITION_COLS_P} FROM paper_position p "
            "JOIN paper_trial t ON t.id = p.paper_trial_id "
            "WHERE t.owner_id = %s AND p.paper_trial_id = %s "
            "AND (%s::text IS NULL OR p.status = %s::text) "
            "ORDER BY p.entry_time, p.id",
            (owner_id, trial_id, status, status),
        )
        return list(await cur.fetchall())


async def list_trades(
    owner_id: str, trial_id: str
) -> list[dict[str, Any]]:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRADE_COLS_P} FROM paper_trade p "
            "JOIN paper_trial t ON t.id = p.paper_trial_id "
            "WHERE t.owner_id = %s AND p.paper_trial_id = %s "
            "ORDER BY p.exit_time, p.id",
            (owner_id, trial_id),
        )
        return list(await cur.fetchall())


async def close_position(
    owner_id: str,
    trial_id: str,
    position_id: str,
    *,
    exit_price: float,
    exit_time: datetime,
    fees: float,
    fee_source: str | None,
    net_return: float,
    holding_days: float,
    note: str,
    at: datetime,
) -> dict[str, Any] | None:
    """Close one open position and append its trade; None when not open."""
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        async with conn.transaction():
            await cur.execute(
                f"""
                UPDATE paper_position
                SET status = 'closed', exit_price = %s, exit_time = %s,
                    net_return = %s, updated_at = %s
                WHERE paper_trial_id = %s AND id = %s AND status = 'open'
                  AND EXISTS (
                      SELECT 1 FROM paper_trial t
                      WHERE t.id = paper_position.paper_trial_id
                        AND t.owner_id = %s
                  )
                RETURNING {_POSITION_COLS}
                """,
                (
                    exit_price,
                    exit_time,
                    net_return,
                    at,
                    trial_id,
                    position_id,
                    owner_id,
                ),
            )
            position = await cur.fetchone()
            if position is None:
                return None
            await cur.execute(
                f"""
                INSERT INTO paper_trade (
                    paper_trial_id, symbol, market, side, qty, entry_price,
                    exit_price, entry_time, exit_time, fees, fee_source,
                    net_return, holding_days, note
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {_TRADE_COLS}
                """,
                (
                    trial_id,
                    position["symbol"],
                    position["market"],
                    position["side"],
                    position["qty"],
                    position["entry_price"],
                    exit_price,
                    position["entry_time"],
                    exit_time,
                    fees,
                    fee_source,
                    net_return,
                    holding_days,
                    note,
                ),
            )
            trade = await cur.fetchone()
            return {"position": position, "trade": trade}


async def latest_for_strategy_trial(
    owner_id: str, strategy_trial_id: str
) -> dict[str, Any] | None:
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_TRIAL_COLS} FROM paper_trial "
            "WHERE owner_id = %s AND strategy_trial_id = %s "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (owner_id, strategy_trial_id),
        )
        return await cur.fetchone()

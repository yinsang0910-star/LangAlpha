"""The real migration chains against a scratch PostgreSQL: upgrade is
idempotent, and a downgrade followed by an upgrade comes back to head.

The unit tests only read the migration files. These run Alembic and
``src.packs.migrate`` on the database the integration fixture builds, so the
CHECK/column history of migrations 198-208 and the finance pack's chain are
exercised as deployed.
"""

from __future__ import annotations

import os

import pytest
from alembic import command

from src.packs import migrate

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]


@pytest.fixture(autouse=True)
def _scratch_database_only():
    name = os.environ.get("TEST_DB_NAME", "")
    if not name:
        pytest.skip("TEST_DB_NAME is not set; point TEST_DB_* at a scratch database")
    if name in ("aodink", "postgres"):
        pytest.fail(f"refusing TEST_DB_NAME={name!r}: point TEST_DB_* at a scratch database")


def _sa_url(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


async def _columns(pool, table: str) -> set[str]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s",
                (table,),
            )
        ).fetchall()
    return {row["column_name"] for row in rows}


async def _regclass(pool, name: str):
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT to_regclass(%s) AS reg", (name,))).fetchone()
    return row["reg"]


async def _base_version(pool) -> list[str]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute("SELECT version_num FROM alembic_version ORDER BY 1")
        ).fetchall()
    return [row["version_num"] for row in rows]


async def _pack_version(pool) -> list[str]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute("SELECT version_num FROM alembic_version_finance ORDER BY 1")
        ).fetchall()
    return [row["version_num"] for row in rows]


async def test_alembic_upgrade_head_is_idempotent_and_reaches_208(test_db_pool, test_db_uri):
    config = migrate.BASE_CHAIN.config(_sa_url(test_db_uri))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    assert await _base_version(test_db_pool) == ["208"]
    for table in (
        "private_asset",
        "broker_snapshot",
        "trial_family",
        "rotation_run",
        "paper_trial",
        "autopilot_order",
    ):
        assert await _regclass(test_db_pool, table) is not None, table
    assert {"dealt_qty", "paper_recorded_at", "paper_skipped_at"} <= await _columns(
        test_db_pool, "autopilot_order"
    )


async def test_packs_migrate_upgrade_is_idempotent_and_reports_current(test_db_pool, test_db_uri):
    db = migrate.Postgres(_sa_url(test_db_uri))
    chains = migrate.pack_chains()
    migrate.upgrade(db, chains)
    migrate.upgrade(db, chains)
    lines = migrate.current(db, chains)
    assert any(line.split()[:3] == ["base", "208", "208"] for line in lines), lines
    assert any(line.split()[:3] == ["finance", "0003", "0003"] for line in lines), lines
    assert migrate.unknown(db, chains) == []
    assert await _base_version(test_db_pool) == ["208"]
    assert await _pack_version(test_db_pool) == ["0003"]


async def test_base_downgrade_208_to_207_then_upgrade_restores_columns(test_db_pool, test_db_uri):
    db = migrate.Postgres(_sa_url(test_db_uri))
    chains = migrate.pack_chains()
    migrate.upgrade(db, chains)
    try:
        migrate.downgrade(db, migrate.BASE_CHAIN, "207", chains)
        assert await _base_version(test_db_pool) == ["207"]
        assert "fee_source" not in await _columns(test_db_pool, "paper_position")
        assert "fee_source" not in await _columns(test_db_pool, "paper_trade")
        assert "benchmark" not in await _columns(test_db_pool, "strategy_trial")
        assert await _regclass(test_db_pool, "private_asset") is not None
    finally:
        migrate.upgrade(db, chains)
    assert await _base_version(test_db_pool) == ["208"]
    assert {"fee_source", "new_risk"} <= await _columns(test_db_pool, "paper_position")
    assert {"fee_source", "net_return"} <= await _columns(test_db_pool, "paper_trade")
    assert {"benchmark", "state"} <= await _columns(test_db_pool, "strategy_trial")


async def test_finance_pack_downgrade_0003_then_upgrade_restores_translations(
    test_db_pool, test_db_uri
):
    db = migrate.Postgres(_sa_url(test_db_uri))
    chains = migrate.pack_chains()
    finance = next(chain for chain in chains if chain.name == "finance")
    migrate.upgrade(db, chains)
    try:
        migrate.downgrade(db, finance, "0002", chains)
        assert await _pack_version(test_db_pool) == ["0002"]
        assert "translations" not in await _columns(test_db_pool, "market_insights")
    finally:
        migrate.upgrade(db, [finance], base=False)
    assert await _pack_version(test_db_pool) == ["0003"]
    assert "translations" in await _columns(test_db_pool, "market_insights")
    assert await _base_version(test_db_pool) == ["208"]

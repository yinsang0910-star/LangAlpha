"""Aodink's SQL contract against a real PostgreSQL (migrations 198-208).

The unit tests fake the pool; only PostgreSQL shows the CHECK, FK and UNIQUE
enforcement, the partial unique index on open autopilot orders, transaction
rollback of one snapshot bundle, the tsvector search, ``DISTINCT ON`` reads and
the jsonb queries these tables rely on. Point TEST_DB_* at a scratch database:
production's name is refused here.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest

from src.server.database import autopilot as ap_db
from src.server.database import ledger as ledger_db
from src.server.database import paper_trials as pt_db
from src.server.database import rotation as rotation_db
from src.server.database import strategy_trials as st_db

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("patched_get_db_connection"),
]


@pytest.fixture(autouse=True)
def _scratch_database_only():
    name = os.environ.get("TEST_DB_NAME", "")
    if not name:
        pytest.skip("TEST_DB_NAME is not set; point TEST_DB_* at a scratch database")
    if name in ("aodink", "postgres"):
        pytest.fail(f"refusing TEST_DB_NAME={name!r}: point TEST_DB_* at a scratch database")


def _owner(prefix: str) -> str:
    return f"w1c-{prefix}-{uuid.uuid4().hex[:10]}"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


async def _insert_asset(conn, owner, *, kind="principle", title="Rule", scope=None) -> str:
    row = await (
        await conn.execute(
            "INSERT INTO private_asset (owner_id, kind, title, created_by, scope) "
            "VALUES (%s, %s, %s, 'owner', %s::jsonb) RETURNING asset_id",
            (owner, kind, title, json.dumps(scope or {})),
        )
    ).fetchone()
    return str(row["asset_id"])


async def _insert_version(conn, asset_id, version_no, *, title="Rule", approved=False, start=None, end=None):
    await conn.execute(
        "INSERT INTO private_asset_version "
        "(asset_id, version_no, title, content_hash, changed_by, effective_from, effective_to, approved_at) "
        "VALUES (%s, %s, %s, %s, 'owner', %s, %s, %s)",
        (asset_id, version_no, title, f"h{version_no}", start, end, start if approved else None),
    )


async def _make_trial(owner, family_key="fam-1"):
    family_id = await st_db.get_or_create_family(owner, family_key)
    return await st_db.create_trial(
        owner,
        name="Trial",
        template="tpl",
        params={"a": 1},
        symbols=["000001.SZ"],
        start_date=date(2025, 1, 2),
        end_date=date(2025, 6, 30),
        initial_capital=100000.0,
        fee_config={"commission": 0.0003},
        slippage_bps=2.0,
        impact_bps=1.0,
        benchmark=None,
        family_id=family_id,
    )


async def _make_paper(owner, *, strategy_trial_id=None):
    return await pt_db.create_trial(
        owner,
        name="Paper",
        template="tpl",
        params={"a": 1},
        symbols=["000001.SZ"],
        account_id="paper-acc",
        strategy_trial_id=strategy_trial_id,
        started_at=_now(),
    )


async def _make_order(owner, **overrides):
    values = {
        "order_id": str(uuid.uuid4()),
        "run_id": None,
        "symbol": "00700.HK",
        "market": "HK",
        "side": "BUY",
        "qty": 100.0,
        "price": 300.0,
        "order_type": "NORMAL",
        "trd_env": "SIMULATE",
        "account_id": "acc-1",
        "action": "enter",
        "state": "proposed",
        "idempotency_key": str(uuid.uuid4()),
        "created_at": _now(),
    }
    values.update(overrides)
    return await ap_db.create_order(owner, **values)


async def _insert_rotation_run(conn, owner, *, status="done", trigger="scheduled") -> str:
    row = await (
        await conn.execute(
            "INSERT INTO rotation_run (owner_id, trigger, config, universe_count, ranked_count, status, error) "
            "VALUES (%s, %s, '{}'::jsonb, 4, 2, %s, NULL) RETURNING id::text AS id",
            (owner, trigger, status),
        )
    ).fetchone()
    return row["id"]


async def _insert_rotation_item(conn, run_id, code, *, rank=None, action="enter"):
    await conn.execute(
        "INSERT INTO rotation_run_item (run_id, code, rank, score, factors, action, reason) "
        "VALUES (%s, %s, %s, %s, '{}'::jsonb, %s, '')",
        (run_id, code, rank, None if rank is None else 1.0, action),
    )


# ---------------------------------------------------------------------------
# Private assets (198/199)
# ---------------------------------------------------------------------------


async def test_private_asset_kind_check_rejects_unknown_and_accepts_expanded(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "INSERT INTO private_asset (owner_id, kind, title, created_by) "
                "VALUES (%s, 'not-a-kind', 'x', 'owner')",
                (owner,),
            )
        for kind in ("constraint", "policy", "framework", "note"):
            assert await _insert_asset(conn, owner, kind=kind, title=kind)


async def test_private_asset_owner_foreign_key_rejects_unknown_user(test_db_pool):
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await conn.execute(
                "INSERT INTO private_asset (owner_id, kind, title, created_by) "
                "VALUES ('ghost-w1c', 'principle', 'x', 'owner')"
            )


async def test_private_asset_version_unique_per_asset_conflicts(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    async with test_db_pool.connection() as conn:
        aid = await _insert_asset(conn, owner)
        await _insert_version(conn, aid, 1)
        with pytest.raises(psycopg.errors.UniqueViolation):
            await _insert_version(conn, aid, 1)


async def test_private_asset_effective_window_check_rejects_inverted(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    async with test_db_pool.connection() as conn:
        aid = await _insert_asset(conn, owner)
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE private_asset SET effective_from = NOW(), "
                "effective_to = NOW() - INTERVAL '1 day' WHERE asset_id = %s",
                (aid,),
            )
        await conn.execute(
            "UPDATE private_asset SET effective_from = NOW() - INTERVAL '2 days', "
            "effective_to = NOW() - INTERVAL '1 day' WHERE asset_id = %s",
            (aid,),
        )


async def test_private_asset_fts_search_matches_and_scope_contains(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    async with test_db_pool.connection() as conn:
        aid = await _insert_asset(
            conn, owner, title="Stop loss rule", scope={"market": "cn", "tags": ["value", "dividend"]}
        )
        await conn.execute(
            "UPDATE private_asset SET search = to_tsvector('simple', %s) WHERE asset_id = %s",
            ("Never move a stop wider", aid),
        )
        hit = await (
            await conn.execute(
                "SELECT asset_id::text AS id FROM private_asset "
                "WHERE owner_id = %s AND search @@ plainto_tsquery('simple', %s)",
                (owner, "stop wider"),
            )
        ).fetchall()
        miss = await (
            await conn.execute(
                "SELECT asset_id::text AS id FROM private_asset "
                "WHERE owner_id = %s AND search @@ plainto_tsquery('simple', %s)",
                (owner, "dividend"),
            )
        ).fetchall()
        assert [r["id"] for r in hit] == [aid]
        assert miss == []
        scoped = await (
            await conn.execute(
                "SELECT count(*) AS n FROM private_asset "
                "WHERE owner_id = %s AND scope @> '{\"market\":\"cn\"}'::jsonb "
                "AND scope @> '{\"tags\":[\"value\"]}'::jsonb",
                (owner,),
            )
        ).fetchone()
        other = await (
            await conn.execute(
                "SELECT count(*) AS n FROM private_asset "
                "WHERE owner_id = %s AND scope @> '{\"market\":\"us\"}'::jsonb",
                (owner,),
            )
        ).fetchone()
        assert scoped["n"] == 1 and other["n"] == 0


async def test_private_asset_distinct_on_effective_version_at_time(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    now = _now()
    t0, t1 = now - timedelta(days=3), now - timedelta(days=1)
    async with test_db_pool.connection() as conn:
        aid = await _insert_asset(conn, owner)
        await _insert_version(conn, aid, 1, title="v1", approved=True, start=t0, end=t1)
        await _insert_version(conn, aid, 2, title="v2", approved=True, start=t1, end=None)

        async def at(moment):
            row = await (
                await conn.execute(
                    """
                    SELECT DISTINCT ON (asset_id) asset_id::text AS id, version_no, title
                    FROM private_asset_version
                    WHERE asset_id = %s AND approved_at IS NOT NULL
                      AND effective_from <= %s
                      AND (effective_to IS NULL OR effective_to > %s)
                    ORDER BY asset_id, effective_from DESC, version_no DESC
                    """,
                    (aid, moment, moment),
                )
            ).fetchone()
            return row

        before = await at(t0 + timedelta(hours=1))
        after = await at(t1 + timedelta(hours=1))
        expired = await at(t0 - timedelta(hours=1))
        assert (before["version_no"], before["title"]) == (1, "v1")
        assert (after["version_no"], after["title"]) == (2, "v2")
        assert expired is None


# ---------------------------------------------------------------------------
# Broker ledger (200)
# ---------------------------------------------------------------------------


async def test_ledger_account_upsert_on_natural_key(test_db_pool):
    owner = _owner("acct")
    t0 = _now()
    await ledger_db.upsert_accounts(
        owner,
        [{"acc_id": 101, "trd_env": "SIMULATE", "acc_type": "A", "markets": ["HK"], "raw": {"v": 1}}],
        t0,
    )
    await ledger_db.upsert_accounts(
        owner,
        [{"acc_id": 101, "trd_env": "SIMULATE", "acc_type": "B", "markets": ["HK", "US"], "raw": {"v": 2}}],
        t0 + timedelta(seconds=10),
    )
    accounts = await ledger_db.list_accounts(owner)
    assert len(accounts) == 1
    assert accounts[0]["acc_type"] == "B" and accounts[0]["markets"] == ["HK", "US"]
    assert accounts[0]["first_seen"] < accounts[0]["last_seen"]


async def test_ledger_snapshot_append_and_latest_observed(test_db_pool):
    owner = _owner("snap")
    t0 = _now()
    run_id = await ledger_db.start_sync_run(owner, t0)
    first = await ledger_db.record_account_sync(
        owner_id=owner, run_id=run_id, acc_id=201, trd_env="SIMULATE", observed_at=t0,
        funds={"cash": Decimal("1.5"), "total_assets": Decimal("10"), "market_val": Decimal("8.5"), "currency": "HKD"},
        positions=[], orders=[], findings=[],
    )
    second = await ledger_db.record_account_sync(
        owner_id=owner, run_id=run_id, acc_id=201, trd_env="SIMULATE", observed_at=t0 + timedelta(hours=1),
        funds={"cash": Decimal("2"), "total_assets": Decimal("12"), "market_val": Decimal("10"), "currency": "HKD"},
        positions=[], orders=[], findings=[],
    )
    latest = await ledger_db.latest_snapshot(owner, 201)
    series = await ledger_db.snapshot_equity_series(owner, 201)
    assert second["snapshot_id"] > first["snapshot_id"]
    assert latest["snapshot_id"] == second["snapshot_id"]
    assert [row["equity"] for row in series] == [Decimal("10"), Decimal("12")]


async def test_ledger_position_unique_per_snapshot_code_conflicts(test_db_pool):
    owner = _owner("pos-uq")
    t0 = _now()
    async with test_db_pool.connection() as conn:
        sid = (
            await (
                await conn.execute(
                    "INSERT INTO broker_snapshot (owner_id, acc_id, trd_env, observed_at) "
                    "VALUES (%s, 301, 'SIMULATE', %s) RETURNING snapshot_id",
                    (owner, t0),
                )
            ).fetchone()
        )["snapshot_id"]
        await conn.execute(
            "INSERT INTO broker_position (snapshot_id, owner_id, acc_id, trd_env, code, qty, as_of) "
            "VALUES (%s, %s, 301, 'SIMULATE', '000001.SZ', 100, %s)",
            (sid, owner, t0),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            await conn.execute(
                "INSERT INTO broker_position (snapshot_id, owner_id, acc_id, trd_env, code, qty, as_of) "
                "VALUES (%s, %s, 301, 'SIMULATE', '000001.SZ', 200, %s)",
                (sid, owner, t0),
            )


async def test_ledger_position_cascades_with_snapshot(test_db_pool):
    owner = _owner("pos-cas")
    t0 = _now()
    async with test_db_pool.connection() as conn:
        sid = (
            await (
                await conn.execute(
                    "INSERT INTO broker_snapshot (owner_id, acc_id, trd_env, observed_at) "
                    "VALUES (%s, 302, 'SIMULATE', %s) RETURNING snapshot_id",
                    (owner, t0),
                )
            ).fetchone()
        )["snapshot_id"]
        await conn.execute(
            "INSERT INTO broker_position (snapshot_id, owner_id, acc_id, trd_env, code, qty, as_of) "
            "VALUES (%s, %s, 302, 'SIMULATE', '00700.HK', 5, %s)",
            (sid, owner, t0),
        )
        await conn.execute("DELETE FROM broker_snapshot WHERE snapshot_id = %s", (sid,))
        left = await (
            await conn.execute("SELECT count(*) AS n FROM broker_position WHERE snapshot_id = %s", (sid,))
        ).fetchone()
        assert left["n"] == 0


async def test_ledger_order_upsert_updates_fill(test_db_pool):
    owner = _owner("order")
    t0 = _now()
    run_id = await ledger_db.start_sync_run(owner, t0)
    order = {
        "order_id": "ord-1", "code": "00700.HK", "side": "BUY", "order_type": "NORMAL",
        "qty": Decimal("100"), "price": Decimal("300"), "status": "SUBMITTING",
        "filled_qty": Decimal("0"), "idempotency_key": "idem-1",
    }
    await ledger_db.record_account_sync(
        owner_id=owner, run_id=run_id, acc_id=401, trd_env="SIMULATE", observed_at=t0,
        funds={"cash": Decimal("1")}, positions=[], orders=[order], findings=[],
    )
    before = await ledger_db.previous_order_fills(owner, 401, "SIMULATE")
    order = {**order, "status": "FILLED", "filled_qty": Decimal("100"), "avg_price": Decimal("299.5")}
    await ledger_db.record_account_sync(
        owner_id=owner, run_id=run_id, acc_id=401, trd_env="SIMULATE", observed_at=t0 + timedelta(minutes=1),
        funds={"cash": Decimal("1")}, positions=[], orders=[order], findings=[],
    )
    orders = await ledger_db.list_orders(owner, 401)
    assert len(orders) == 1 and orders[0]["status"] == "FILLED"
    assert orders[0]["filled_qty"] == Decimal("100")
    assert before["ord-1"] == Decimal("0")


async def test_ledger_record_account_sync_rolls_back_on_bad_finding(test_db_pool):
    owner = _owner("txn")
    t0 = _now()
    run_id = await ledger_db.start_sync_run(owner, t0)
    with pytest.raises(psycopg.errors.CheckViolation):
        await ledger_db.record_account_sync(
            owner_id=owner, run_id=run_id, acc_id=501, trd_env="SIMULATE", observed_at=t0,
            funds={"cash": Decimal("1")},
            positions=[{"code": "000001.SZ", "qty": Decimal("10")}],
            orders=[],
            findings=[{"kind": "mismatch", "severity": "bogus"}],
        )
    async with test_db_pool.connection() as conn:
        snaps = await (
            await conn.execute(
                "SELECT count(*) AS n FROM broker_snapshot WHERE owner_id = %s AND acc_id = 501", (owner,)
            )
        ).fetchone()
        pos = await (
            await conn.execute(
                "SELECT count(*) AS n FROM broker_position WHERE owner_id = %s AND acc_id = 501", (owner,)
            )
        ).fetchone()
    assert snaps["n"] == 0 and pos["n"] == 0


async def test_ledger_sync_run_status_check_and_owner_isolation(test_db_pool):
    owner, other = _owner("run"), _owner("run-other")
    t0 = _now()
    run_id = await ledger_db.start_sync_run(owner, t0)
    orphan_id = await ledger_db.start_sync_run(owner, t0 + timedelta(seconds=1))
    await ledger_db.finish_sync_run(
        owner, run_id, finished_at=t0 + timedelta(seconds=5), status="succeeded",
        accounts=[], counts={"positions": 0}, errors=[],
    )
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE ledger_sync_run SET status = 'weird' WHERE run_id = %s", (run_id,)
            )
    assert await ledger_db.recover_orphaned_runs(owner, at=t0 + timedelta(minutes=1)) == 1
    runs = await ledger_db.list_sync_runs(owner)
    by_id = {row["run_id"]: row for row in runs}
    assert by_id[run_id]["status"] == "succeeded"
    assert by_id[orphan_id]["status"] == "failed"
    assert by_id[orphan_id]["errors"][0]["code"] == "orphaned"
    assert await ledger_db.list_sync_runs(other) == []


# ---------------------------------------------------------------------------
# Strategy trials (201)
# ---------------------------------------------------------------------------


async def test_trial_family_unique_per_owner(test_db_pool):
    owner = _owner("fam")
    first = await st_db.get_or_create_family(owner, "momentum")
    again = await st_db.get_or_create_family(owner, "momentum")
    other = await st_db.get_or_create_family(_owner("fam-other"), "momentum")
    assert first == again and other != first
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.UniqueViolation):
            await conn.execute(
                "INSERT INTO trial_family (owner_id, family_key) VALUES (%s, %s)", (owner, "momentum")
            )


async def test_strategy_trial_state_check_rejects_unknown(test_db_pool):
    owner = _owner("trial")
    trial = await _make_trial(owner)
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE strategy_trial SET state = 'weird' WHERE id = %s", (trial["id"],)
            )
    # The real write paths: start_run moves draft -> backtesting; a completed
    # passing run on the latest run moves backtesting -> validated.
    run = await st_db.start_run(owner, trial["id"])
    assert (await st_db.get_trial(owner, trial["id"]))["state"] == "backtesting"
    decided = _now()
    await st_db.finish_run(
        owner, run["id"], status="completed",
        metrics={
            "version": "1",
            "daily_returns": {"2027-01-04": 0.01},
            "decision_time": decided.isoformat(),
        },
        layers={}, verdict={"passed": True}, error=None, finished_at=decided,
    )
    assert (await st_db.get_trial(owner, trial["id"]))["state"] == "validated"


async def test_strategy_trial_family_delete_sets_null(test_db_pool):
    owner = _owner("trial-fam")
    trial = await _make_trial(owner)
    assert trial["family_id"] is not None
    async with test_db_pool.connection() as conn:
        await conn.execute("DELETE FROM trial_family WHERE id = %s", (trial["family_id"],))
    assert (await st_db.get_trial(owner, trial["id"]))["family_id"] is None


async def test_strategy_trial_run_unique_trial_run_no(test_db_pool):
    owner = _owner("run-uq")
    trial = await _make_trial(owner)
    first = await st_db.start_run(owner, trial["id"])
    second = await st_db.start_run(owner, trial["id"])
    assert (first["run_no"], second["run_no"]) == (1, 2)
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.UniqueViolation):
            await conn.execute(
                "INSERT INTO strategy_trial_run (trial_id, owner_id, run_no) VALUES (%s, %s, 2)",
                (trial["id"], owner),
            )


async def test_strategy_trial_run_run_no_must_be_positive(test_db_pool):
    owner = _owner("run-chk")
    trial = await _make_trial(owner)
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "INSERT INTO strategy_trial_run (trial_id, owner_id, run_no) VALUES (%s, %s, 0)",
                (trial["id"], owner),
            )


async def test_strategy_trial_run_cascades_and_jsonb_series_query(test_db_pool):
    owner = _owner("series")
    trial = await _make_trial(owner)
    run = await st_db.start_run(owner, trial["id"])
    decided = _now()
    daily = {"2027-01-04": 0.01, "2027-01-05": -0.02}
    finished = await st_db.finish_run(
        owner, run["id"], status="completed",
        metrics={
            "version": "1",
            "daily_returns": daily,
            "decision_time": decided.isoformat(),
        },
        layers={"L1": {"pass": True}}, verdict={"passed": False}, error=None,
        finished_at=decided,
    )
    assert finished["metrics"]["version"] == "1"
    assert finished["metrics"]["daily_returns"]["2027-01-04"] == pytest.approx(0.01)
    # list_family_series is point-in-time: only runs decided by as_of, dated daily.
    assert await st_db.list_family_series(trial["family_id"], as_of=decided - timedelta(days=1)) == []
    series = await st_db.list_family_series(trial["family_id"], as_of=decided + timedelta(seconds=1))
    assert len(series) == 1
    assert series[0]["version"] == "1"
    assert series[0]["daily"]["2027-01-04"] == pytest.approx(0.01)
    assert series[0]["daily"]["2027-01-05"] == pytest.approx(-0.02)
    # A legacy undated returns array is rejected by the dated-series contract.
    legacy = await st_db.start_run(owner, trial["id"])
    await st_db.finish_run(
        owner, legacy["id"], status="completed",
        metrics={"strategy_returns": [0.03], "decision_time": decided.isoformat()},
        layers={}, verdict={"passed": False}, error=None, finished_at=decided,
    )
    assert len(await st_db.list_family_series(trial["family_id"], as_of=decided + timedelta(seconds=1))) == 1
    async with test_db_pool.connection() as conn:
        await conn.execute("DELETE FROM strategy_trial WHERE id = %s", (trial["id"],))
        left = await (
            await conn.execute(
                "SELECT count(*) AS n FROM strategy_trial_run WHERE trial_id = %s", (trial["id"],)
            )
        ).fetchone()
    assert left["n"] == 0


# ---------------------------------------------------------------------------
# Paper trials (203/208)
# ---------------------------------------------------------------------------


async def test_paper_trial_defaults_and_strategy_link_set_null(test_db_pool):
    owner = _owner("paper")
    trial = await _make_trial(owner)
    paper = await _make_paper(owner, strategy_trial_id=trial["id"])
    assert paper["state"] == "running" and paper["ended_at"] is None
    assert await pt_db.get_trial(_owner("someone"), paper["id"]) is None
    async with test_db_pool.connection() as conn:
        await conn.execute("DELETE FROM strategy_trial WHERE id = %s", (trial["id"],))
    assert (await pt_db.get_trial(owner, paper["id"]))["strategy_trial_id"] is None
    assert (await pt_db.trial_owner(paper["id"])) == owner
    assert (await pt_db.list_trials(owner, state="running"))[0]["id"] == paper["id"]
    updated = await pt_db.set_state(owner, paper["id"], "stopped", at=_now(), ended_at=_now())
    assert updated["state"] == "stopped" and updated["ended_at"] is not None


async def test_paper_position_side_and_positive_checks(test_db_pool):
    owner = _owner("paper-chk")
    paper = await _make_paper(owner)
    async with test_db_pool.connection() as conn:
        base = (
            "INSERT INTO paper_position (paper_trial_id, symbol, market, side, qty, entry_price, entry_time) "
            "VALUES (%s, '000001.SZ', 'CN', %s, %s, %s, NOW())"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(base, (paper["id"], "flat", 100, 10))
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(base, (paper["id"], "long", 0, 10))
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(base, (paper["id"], "long", 100, -1))
        await conn.execute(base, (paper["id"], "long", 100, 10))


async def test_paper_position_close_appends_one_trade(test_db_pool):
    owner = _owner("paper-close")
    paper = await _make_paper(owner)
    t0 = _now()
    pos = await pt_db.create_position(
        owner, paper["id"], symbol="000001.SZ", market="CN", side="long", qty=100.0,
        multiplier=1.0, entry_price=10.0, entry_time=t0, stop_price=9.0, new_risk=1.0,
        fees=2.5, fee_source="estimated", at=t0,
    )
    assert pos["status"] == "open" and pos["fees"] == Decimal("2.5")
    closed = await pt_db.close_position(
        owner, paper["id"], pos["id"], qty=Decimal("100"), expected_qty=Decimal("100"),
        multiplier=Decimal("1"), exit_price=11.0, exit_time=t0 + timedelta(days=3),
        fees=5.0, fee_source="actual", net_return=0.1, holding_days=3.0, note="target", at=t0 + timedelta(days=3),
    )
    position, trade = closed["position"], closed["trade"]
    assert position["status"] == "closed" and position["fees"] == Decimal("2.5")
    assert trade["fees"] == Decimal("5.0") and trade["note"] == "target"
    assert trade["net_return"] == Decimal("0.10000000")
    assert float(trade["multiplier"]) == 1.0 and float(position["multiplier"]) == 1.0
    again = await pt_db.close_position(
        owner, paper["id"], pos["id"], qty=Decimal("100"), expected_qty=Decimal("100"),
        multiplier=Decimal("1"), exit_price=12.0, exit_time=t0 + timedelta(days=4),
        fees=1.0, fee_source="actual", net_return=0.2, holding_days=4.0, note="dup", at=t0 + timedelta(days=4),
    )
    assert again is None
    assert len(await pt_db.list_trades(owner, paper["id"])) == 1
    assert [p["id"] for p in await pt_db.list_positions(owner, paper["id"], status="closed")] == [pos["id"]]


async def test_paper_trade_fee_source_check(test_db_pool):
    owner = _owner("paper-fee")
    paper = await _make_paper(owner)
    t0 = _now()
    pos = await pt_db.create_position(
        owner, paper["id"], symbol="000001.SZ", market="CN", side="long", qty=100.0,
        multiplier=1.0, entry_price=10.0, entry_time=t0, stop_price=None,
        new_risk=None, fees=1.0, fee_source="estimated", at=t0,
    )
    await pt_db.close_position(
        owner, paper["id"], pos["id"], qty=Decimal("100"), expected_qty=Decimal("100"),
        multiplier=Decimal("1"), exit_price=11.0, exit_time=t0, fees=2.0,
        fee_source="actual", net_return=0.1, holding_days=1.0, note="", at=t0,
    )
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE paper_trade SET fee_source = 'bogus' WHERE paper_trial_id = %s", (paper["id"],)
            )
        await conn.execute(
            "UPDATE paper_trade SET fee_source = 'mixed' WHERE paper_trial_id = %s", (paper["id"],)
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE paper_position SET fee_source = 'mixed' WHERE paper_trial_id = %s", (paper["id"],)
            )


async def test_paper_trade_numeric_scale_and_owner_isolation(test_db_pool):
    owner, other = _owner("paper-scale"), _owner("paper-other")
    paper = await _make_paper(owner)
    t0 = _now()
    pos = await pt_db.create_position(
        owner, paper["id"], symbol="000001.SZ", market="CN", side="long", qty=100.0,
        multiplier=100.0, entry_price=10.0, entry_time=t0, stop_price=None,
        new_risk=None, fees=1.0, fee_source=None, at=t0,
    )
    await pt_db.close_position(
        owner, paper["id"], pos["id"], qty=Decimal("100"), expected_qty=Decimal("100"),
        multiplier=Decimal("100"), exit_price=10.5, exit_time=t0, fees=2.0,
        fee_source="paper", net_return=0.12345678, holding_days=2.0, note="", at=t0,
    )
    trades = await pt_db.list_trades(owner, paper["id"])
    assert trades[0]["net_return"] == Decimal("0.12345678")
    assert float(trades[0]["multiplier"]) == 100.0
    assert await pt_db.list_trades(other, paper["id"]) == []
    assert await pt_db.get_position(other, paper["id"], pos["id"]) is None
    assert await pt_db.latest_trial_by_template(owner, "tpl") is not None
    assert await pt_db.latest_for_strategy_trial(owner, str(uuid.uuid4())) is None


async def test_paper_position_cascades_from_trial_delete(test_db_pool):
    owner = _owner("paper-cas")
    paper = await _make_paper(owner)
    t0 = _now()
    pos = await pt_db.create_position(
        owner, paper["id"], symbol="000001.SZ", market="CN", side="long", qty=100.0,
        multiplier=100.0, entry_price=10.0, entry_time=t0, stop_price=None,
        new_risk=None, fees=1.0, fee_source=None, at=t0,
    )
    await pt_db.close_position(
        owner, paper["id"], pos["id"], qty=Decimal("100"), expected_qty=Decimal("100"),
        multiplier=Decimal("1"), exit_price=10.5, exit_time=t0, fees=2.0,
        fee_source="paper", net_return=0.01, holding_days=1.0, note="", at=t0,
    )
    async with test_db_pool.connection() as conn:
        await conn.execute("DELETE FROM paper_trial WHERE id = %s", (paper["id"],))
        counts = await (
            await conn.execute(
                "SELECT (SELECT count(*) FROM paper_position WHERE paper_trial_id = %s) AS pos, "
                "(SELECT count(*) FROM paper_trade WHERE paper_trial_id = %s) AS trades",
                (paper["id"], paper["id"]),
            )
        ).fetchone()
    assert counts["pos"] == 0 and counts["trades"] == 0


# ---------------------------------------------------------------------------
# Rotation (202)
# ---------------------------------------------------------------------------


async def test_rotation_run_status_check(test_db_pool):
    owner = _owner("rot-chk")
    async with test_db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "INSERT INTO rotation_run (owner_id, trigger, universe_count, ranked_count, status) "
                "VALUES (%s, 'scheduled', 1, 0, 'weird')",
                (owner,),
            )
        run_id = await _insert_rotation_run(conn, owner)
        assert run_id


async def test_rotation_run_item_action_check(test_db_pool):
    owner = _owner("rot-act")
    async with test_db_pool.connection() as conn:
        run_id = await _insert_rotation_run(conn, owner)
        with pytest.raises(psycopg.errors.CheckViolation):
            await _insert_rotation_item(conn, run_id, "600519.SH", rank=1, action="buy")
        await _insert_rotation_item(conn, run_id, "600519.SH", rank=1, action="enter")


async def test_rotation_run_item_unique_run_code(test_db_pool):
    owner = _owner("rot-uq")
    async with test_db_pool.connection() as conn:
        run_id = await _insert_rotation_run(conn, owner)
        await _insert_rotation_item(conn, run_id, "600519.SH", rank=1)
        with pytest.raises(psycopg.errors.UniqueViolation):
            await _insert_rotation_item(conn, run_id, "600519.SH", rank=2)


async def test_rotation_run_delete_cascades_items(test_db_pool):
    owner = _owner("rot-cas")
    async with test_db_pool.connection() as conn:
        run_id = await _insert_rotation_run(conn, owner)
        await _insert_rotation_item(conn, run_id, "600519.SH", rank=1)
        await conn.execute("DELETE FROM rotation_run WHERE id = %s", (run_id,))
        gone = await (
            await conn.execute("SELECT count(*) AS n FROM rotation_run_item WHERE run_id = %s", (run_id,))
        ).fetchone()
    assert gone["n"] == 0


async def test_rotation_run_items_rank_nulls_last_and_get_run(test_db_pool):
    owner, other = _owner("rot-read"), _owner("rot-other")
    async with test_db_pool.connection() as conn:
        run_id = await _insert_rotation_run(conn, owner)
        await _insert_rotation_item(conn, run_id, "A.SZ", rank=2)
        await _insert_rotation_item(conn, run_id, "Z.SZ", rank=None, action="watch")
        await _insert_rotation_item(conn, run_id, "B.SZ", rank=1)
        await _insert_rotation_item(conn, run_id, "M.SZ", rank=None, action="exit")
    run = await rotation_db.get_run(owner, run_id)
    assert [item["code"] for item in run["items"]] == ["B.SZ", "A.SZ", "M.SZ", "Z.SZ"]
    assert await rotation_db.get_run(other, run_id) is None
    assert [r["id"] for r in await rotation_db.list_runs(owner)] == [run_id]
    assert await rotation_db.run_owner(run_id) == owner


# ---------------------------------------------------------------------------
# Autopilot (204-209)
# ---------------------------------------------------------------------------


async def test_autopilot_open_side_partial_unique_blocks_duplicate(test_db_pool):
    owner = _owner("ap-uq")
    first = await _make_order(owner)
    assert first["state"] == "proposed"
    with pytest.raises(psycopg.errors.UniqueViolation):
        await _make_order(owner)
    sell = await _make_order(owner, side="SELL", action="exit")
    assert sell["side"] == "SELL"
    # 209: the open-side key adds trd_env and account_id.
    other_account = await _make_order(owner, account_id="acc-2")
    same_symbol_other_env = await _make_order(owner, trd_env="REAL")
    assert other_account["account_id"] == "acc-2" and same_symbol_other_env["trd_env"] == "REAL"
    other_owner = await _make_order(_owner("ap-other"))
    assert other_owner["owner_id"] != first["owner_id"]
    # 209: 'cancelling' is a blocking state and carries the same unique key.
    cancelling = await _make_order(owner, symbol="CANCEL.HK", account_id="acc-cancel")
    await ap_db.update_order(
        owner, cancelling["id"], from_states=["proposed"], values={"state": "cancelling"}
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        await _make_order(owner, symbol="CANCEL.HK", account_id="acc-cancel")
    async with test_db_pool.connection() as conn:
        index = await (
            await conn.execute(
                "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
                "AND indexname = 'uq_autopilot_order_open_side'"
            )
        ).fetchone()
        assert index is not None
        assert "(owner_id, trd_env, account_id, symbol, side)" in index["indexdef"]
        assert "cancelling" in index["indexdef"]
        order_cols = await (
            await conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'autopilot_order'"
            )
        ).fetchall()
        names = {row["column_name"] for row in order_cols}
        assert {
            "filled_at", "reconciled_at", "broker_updated_at", "dealt_avg_price",
            "actual_fee", "paper_trial_id", "paper_recorded_qty", "paper_recorded_value",
            "paper_recorded_fees", "multiplier", "risk_basis", "reprice_pending",
        } <= names
        paper_cols = await (
            await conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name IN ('paper_position', 'paper_trade') "
                "AND column_name = 'multiplier'"
            )
        ).fetchall()
        assert {row["table_name"] for row in paper_cols} == {"paper_position", "paper_trade"}
        account_index = await (
            await conn.execute(
                "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
                "AND indexname = 'idx_paper_trial_account'"
            )
        ).fetchone()
        assert account_index is not None and "account_id" in account_index["indexdef"]


async def test_autopilot_terminal_state_frees_open_side(test_db_pool):
    owner = _owner("ap-free")
    t0 = _now()
    first = await _make_order(owner, created_at=t0)
    filled = await ap_db.update_order(
        owner, first["id"], from_states=["proposed"], values={"state": "filled"}
    )
    assert filled["state"] == "filled"
    second = await _make_order(owner, created_at=t0 + timedelta(seconds=1))
    assert second["state"] == "proposed" and second["id"] != first["id"]
    blocking = await ap_db.blocking_order(
        owner, "00700.HK", states=["proposed", "filled"], account_id="acc-1", trd_env="SIMULATE"
    )
    assert blocking["id"] == second["id"]
    assert await ap_db.blocking_order(
        owner, "00700.HK", states=["proposed", "filled"], account_id="acc-2", trd_env="SIMULATE"
    ) is None


async def test_autopilot_idempotency_key_unique_conflict(test_db_pool):
    owner = _owner("ap-idem")
    key = str(uuid.uuid4())
    await _make_order(owner, idempotency_key=key, symbol="AAA.HK")
    with pytest.raises(psycopg.errors.UniqueViolation):
        await _make_order(owner, idempotency_key=key, symbol="BBB.HK")


async def test_autopilot_order_side_state_and_qty_checks(test_db_pool):
    owner = _owner("ap-chk")
    with pytest.raises(psycopg.errors.CheckViolation):
        await _make_order(owner, side="HOLD", symbol="C1.HK")
    with pytest.raises(psycopg.errors.CheckViolation):
        await _make_order(owner, state="bogus", symbol="C2.HK")
    with pytest.raises(psycopg.errors.CheckViolation):
        await _make_order(owner, qty=0, symbol="C3.HK")
    assert (await _make_order(owner, state="cancelling", symbol="C4.HK"))["state"] == "cancelling"


async def test_autopilot_guarded_transition_unrecorded_distinct_on_and_run_crud(test_db_pool):
    owner, other = _owner("ap-flow"), _owner("ap-other")
    t0 = _now()
    run = await ap_db.create_run(owner, trigger="scheduled")
    finished = await ap_db.finish_run(
        owner, run["id"], status="done", summary={"proposed": 2}, error=None, finished_at=t0
    )
    assert finished["status"] == "done" and (await ap_db.list_runs(owner))[0]["id"] == run["id"]

    order = await _make_order(owner, run_id=run["id"], symbol="ZZZ.HK", created_at=t0)
    assert await ap_db.get_order(other, order["id"]) is None
    assert await ap_db.order_owner(order["id"]) == owner
    assert (
        await ap_db.update_order(owner, order["id"], from_states=["approved"], values={"state": "approved"})
    ) is None
    approved = await ap_db.update_order(
        owner, order["id"], from_states=["proposed"], values={"state": "approved", "policy_verdict": {"ok": True}}
    )
    assert approved["state"] == "approved" and approved["policy_verdict"] == {"ok": True}
    assert (
        await ap_db.update_order(owner, order["id"], from_states=["proposed"], values={"state": "approved"})
    ) is None
    assert (
        await ap_db.update_order(other, order["id"], from_states=["approved"], values={"state": "submitted"})
    ) is None
    with pytest.raises(ValueError):
        await ap_db.update_order(owner, order["id"], from_states=["approved"], values={"symbol": "X"})
    with pytest.raises(ValueError):
        await ap_db.update_order(owner, order["id"], from_states=["approved"], values={})

    # 209: filled_orders_unrecorded retries cumulative unmirrored fills only.
    t1, t2, t3 = (t0 + timedelta(minutes=i) for i in (1, 2, 3))
    pending = await _make_order(owner, symbol="BBB.HK", created_at=t1)
    recorded = await _make_order(owner, symbol="CCC.HK", created_at=t2)
    skipped = await _make_order(owner, symbol="DDD.HK", created_at=t3)
    dry = await _make_order(owner, symbol="EEE.HK", state="dry_run", created_at=t0 + timedelta(minutes=4))
    for row, filled_at in ((pending, t1), (recorded, t2), (skipped, t3)):
        filled_row = await ap_db.update_order(
            owner, row["id"], from_states=["proposed"],
            values={"state": "filled", "dealt_qty": 100.0, "filled_at": filled_at},
        )
        assert filled_row["state"] == "filled" and filled_row["dealt_qty"] == Decimal("100")
    await ap_db.update_order(
        owner, recorded["id"], from_states=["filled"],
        values={"paper_recorded_qty": 100.0, "paper_recorded_at": t2},
    )
    await ap_db.update_order(
        owner, skipped["id"], from_states=["filled"], values={"paper_skipped_at": t3}
    )
    unrecorded = await ap_db.filled_orders_unrecorded(owner)
    assert [row["symbol"] for row in unrecorded] == ["BBB.HK"]

    # 209: latest filled BUY per (account, trd_env), SELL and dry_run excluded.
    t10, t20, t30 = (t0 + timedelta(minutes=i) for i in (10, 20, 30))
    buy_old = await _make_order(owner, symbol="AAA.HK", created_at=t10)
    await ap_db.update_order(
        owner, buy_old["id"], from_states=["proposed"],
        values={"state": "filled", "dealt_qty": 100.0, "filled_at": t10},
    )
    buy_new = await _make_order(owner, symbol="AAA.HK", created_at=t20)
    await ap_db.update_order(
        owner, buy_new["id"], from_states=["proposed"],
        values={"state": "filled", "dealt_qty": 100.0, "filled_at": t20},
    )
    sell = await _make_order(owner, symbol="AAA.HK", side="SELL", action="exit", created_at=t30)
    await ap_db.update_order(
        owner, sell["id"], from_states=["proposed"],
        values={"state": "filled", "dealt_qty": 100.0, "filled_at": t30},
    )
    other_account = await _make_order(owner, symbol="FGH.HK", account_id="acc-2", created_at=t30)
    await ap_db.update_order(
        owner, other_account["id"], from_states=["proposed"],
        values={"state": "filled", "dealt_qty": 100.0, "filled_at": t30},
    )
    latest = await ap_db.latest_filled_buy_times(owner, "acc-1", "SIMULATE")
    assert latest["BBB.HK"] == t1
    assert latest["AAA.HK"] == t20 and latest["AAA.HK"] != t10
    assert "EEE.HK" not in latest and "FGH.HK" not in latest
    assert {"BBB.HK", "CCC.HK", "DDD.HK", "AAA.HK"} <= set(latest)
    assert (await ap_db.latest_filled_buy_times(owner, "acc-2", "SIMULATE"))["FGH.HK"] == t30

    # autopilot_run delete leaves the order with no run.
    async with test_db_pool.connection() as conn:
        await conn.execute("DELETE FROM autopilot_run WHERE id = %s", (run["id"],))
    assert (await ap_db.get_order(owner, order["id"]))["run_id"] is None
    assert await ap_db.get_order(owner, dry["id"]) is not None

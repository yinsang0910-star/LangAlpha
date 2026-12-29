"""Unit tests for the broker account ledger: sync upsert/idempotency, recon
findings, partial errors and the /api/v1/ledger read/trigger routes.

The database module is replaced by an in-memory fake with the same function
contract as ``database/ledger.py``; the OpenD adapter is a fake too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from mcp_servers.futu_opend.adapter import FutuAdapterError
from src.server.app.ledger import router
from src.server.services import ledger as service
from src.server.utils.api import get_current_user_id

NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)


class FakeDb:
    def __init__(self) -> None:
        self.accounts: dict[tuple[int, str], dict] = {}
        self.snapshots: list[dict] = []
        self.positions: list[dict] = []
        self.orders: dict[tuple[int, str, str], dict] = {}
        self.runs: list[dict] = []
        self.findings: list[dict] = []
        self._run_id = self._snapshot_id = self._finding_id = 0

    async def start_sync_run(self, started_at):
        self._run_id += 1
        row = {
            "run_id": self._run_id,
            "started_at": started_at,
            "finished_at": None,
            "status": "running",
            "accounts": [],
            "counts": {},
            "errors": [],
        }
        self.runs.append(row)
        return self._run_id

    async def finish_sync_run(
        self, run_id, *, finished_at, status, accounts, counts, errors
    ):
        row = next(r for r in self.runs if r["run_id"] == run_id)
        row.update(
            finished_at=finished_at,
            status=status,
            accounts=accounts,
            counts=counts,
            errors=errors,
        )

    async def upsert_accounts(self, accounts, seen_at):
        for a in accounts:
            key = (a["acc_id"], a["trd_env"])
            existing = self.accounts.get(key)
            self.accounts[key] = {
                **a,
                "first_seen": existing["first_seen"] if existing else seen_at,
                "last_seen": seen_at,
            }

    async def latest_snapshot(self, acc_id, trd_env=None):
        rows = [
            s
            for s in self.snapshots
            if s["acc_id"] == acc_id and (trd_env is None or s["trd_env"] == trd_env)
        ]
        if not rows:
            return None
        return max(rows, key=lambda s: (s["observed_at"], s["snapshot_id"]))

    async def list_snapshot_positions(self, snapshot_id):
        return [p for p in self.positions if p["snapshot_id"] == snapshot_id]

    async def record_account_sync(
        self,
        *,
        run_id,
        acc_id,
        trd_env,
        observed_at,
        funds,
        positions,
        orders,
        findings,
    ):
        self._snapshot_id += 1
        snapshot_id = self._snapshot_id
        self.snapshots.append(
            {
                "snapshot_id": snapshot_id,
                "run_id": run_id,
                "acc_id": acc_id,
                "trd_env": trd_env,
                "observed_at": observed_at,
                **funds,
            }
        )
        existing_codes = {
            p["code"] for p in self.positions if p["snapshot_id"] == snapshot_id
        }
        for p in positions:
            if p["code"] in existing_codes:
                continue
            self.positions.append(
                {
                    "position_id": len(self.positions) + 1,
                    "snapshot_id": snapshot_id,
                    "acc_id": acc_id,
                    "trd_env": trd_env,
                    **p,
                }
            )
        for o in orders:
            self.orders[(acc_id, trd_env, o["order_id"])] = {
                "acc_id": acc_id,
                "trd_env": trd_env,
                **o,
            }
        for f in findings:
            self._finding_id += 1
            self.findings.append(
                {
                    "finding_id": self._finding_id,
                    "run_id": run_id,
                    "acc_id": acc_id,
                    "trd_env": trd_env,
                    "created_at": observed_at,
                    **f,
                }
            )
        return {
            "snapshot_id": snapshot_id,
            "positions": len(positions),
            "orders": len(orders),
            "findings": len(findings),
        }

    async def list_accounts(self):
        return list(self.accounts.values())

    async def list_orders(self, acc_id, trd_env=None, limit=200):
        return [
            o
            for (a, e, _), o in self.orders.items()
            if a == acc_id and (trd_env is None or e == trd_env)
        ][:limit]

    async def list_sync_runs(self, limit=20):
        return list(reversed(self.runs))[:limit]

    async def list_findings(
        self,
        *,
        run_id=None,
        acc_id=None,
        trd_env=None,
        kind=None,
        severity=None,
        limit=100,
    ):
        rows = [
            f
            for f in self.findings
            if (run_id is None or f["run_id"] == run_id)
            and (acc_id is None or f["acc_id"] == acc_id)
            and (trd_env is None or f["trd_env"] == trd_env)
            and (kind is None or f["kind"] == kind)
            and (severity is None or f["severity"] == severity)
        ]
        return rows[:limit]


class FakeAdapter:
    def __init__(
        self, accounts, funds, positions=None, orders=None, history=None, fail=None
    ):
        self.accounts = accounts
        self.funds = funds
        self._positions = positions or {}
        self._orders = orders or {}
        self._history = history or {}
        self.fail = fail or {}
        self.calls: list[tuple] = []

    def list_accounts(self):
        self.calls.append(("list_accounts",))
        if "list_accounts" in self.fail:
            raise self.fail["list_accounts"]
        return self.accounts

    def account_info(self, acc_id, trd_env, market, **kwargs):
        self.calls.append(("account_info", acc_id, trd_env, market))
        key = ("account_info", acc_id, trd_env)
        if key in self.fail:
            raise self.fail[key]
        return self.funds[(acc_id, trd_env)]

    def positions(self, acc_id, trd_env, market, **kwargs):
        self.calls.append(("positions", acc_id, trd_env, market))
        if ("positions", acc_id, trd_env) in self.fail:
            raise self.fail[("positions", acc_id, trd_env)]
        return self._positions.get((acc_id, trd_env), [])

    def orders(self, acc_id, trd_env, market, **kwargs):
        self.calls.append(("orders", acc_id, trd_env, market))
        return self._orders.get((acc_id, trd_env), [])

    def order_history(self, acc_id, trd_env, market, **kwargs):
        self.calls.append(
            ("order_history", acc_id, trd_env, market, kwargs["start"], kwargs["end"])
        )
        return self._history.get((acc_id, trd_env), [])


def acc(acc_id, trd_env, markets, sim="N/A"):
    return {
        "acc_id": acc_id,
        "trd_env": trd_env,
        "acc_type": "MARGIN",
        "trdmarket_auth": markets,
        "sim_acc_type": sim,
    }


def funds(cash, market_val, total):
    return {
        "cash": cash,
        "total_assets": total,
        "market_val": market_val,
        "currency": "USD",
    }


def pos(code, qty, market_val):
    return {
        "code": code,
        "qty": qty,
        "can_sell_qty": qty,
        "cost_price": 10.0,
        "market_val": market_val,
        "nominal_price": 10.0,
        "currency": "USD",
    }


def order(
    order_id, code, side, qty, filled, status="FILLED_ALL", updated=None, remark=None
):
    return {
        "order_id": order_id,
        "code": code,
        "trd_side": side,
        "order_type": "NORMAL",
        "qty": qty,
        "price": 10.0,
        "order_status": status,
        "dealt_qty": filled,
        "dealt_avg_price": 10.0,
        "create_time": "2026-12-30 01:00:00",
        "update_time": updated or "2026-12-30 01:30:00",
        "remark": remark,
    }


# --- reconciliation (pure) -------------------------------------------------


def test_same_snapshot_consistency_within_tolerance_has_no_finding():
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        [service.normalize_position(pos("US.A", 100, 5000.5), NOW)],
        [],
        None,
        [],
        tolerances={
            "abs": Decimal("1"),
            "rel": Decimal("0"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    assert findings == []


def test_same_snapshot_mismatches_record_market_val_total_and_tolerance():
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 7000)),
        [service.normalize_position(pos("US.A", 100, 4000), NOW)],
        [],
        None,
        [],
        tolerances={
            "abs": Decimal("10"),
            "rel": Decimal("0.01"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    by_kind = {f["kind"]: f for f in findings}
    mv = by_kind["snapshot_market_val_mismatch"]["detail"]
    assert mv["positions_market_val"] == 4000.0
    assert mv["snapshot_market_val"] == 5000.0
    assert mv["diff"] == -1000.0
    assert mv["tolerance"] == {"abs": 10.0, "rel": 0.01, "limit": 60.0}
    total = by_kind["snapshot_total_assets_mismatch"]["detail"]
    assert total["expected_total_assets"] == 6000.0
    assert total["snapshot_total_assets"] == 7000.0
    assert total["diff"] == -1000.0
    assert total["tolerance"]["limit"] == 80.0
    assert all(f["severity"] == "warning" for f in findings)


def test_cross_currency_positions_skip_market_value_check_with_info_finding():
    findings = service.reconcile_account(
        1,
        "REAL",
        service.normalize_funds(
            {
                "cash": 7196.68,
                "market_val": 70399.2128,
                "total_assets": 77595.8971,
                "currency": "HKD",
            }
        ),
        [
            service.normalize_position(
                pos("US.AAPL", 10, 70399.21) | {"currency": "USD"}, NOW
            )
        ],
        [],
        None,
        [],
        tolerances={
            "abs": Decimal("1"),
            "rel": Decimal("0.005"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    assert [f["kind"] for f in findings] == ["cross_currency_positions"]
    assert findings[0]["severity"] == "info"
    assert findings[0]["detail"]["snapshot_currency"] == "HKD"
    assert findings[0]["detail"]["position_currencies"] == ["USD"]


def test_previous_snapshot_cash_swing_and_position_change():
    previous = {
        "snapshot_id": 1,
        "observed_at": NOW - timedelta(days=1),
        "cash": Decimal("100000"),
        "total_assets": Decimal("200000"),
        "market_val": Decimal("100000"),
    }
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(days=1)),
        service.normalize_position(pos("US.B", 10, 1000), NOW - timedelta(days=1)),
    ]
    current = [
        service.normalize_position(pos("US.A", 150, 7500), NOW),
        service.normalize_position(pos("US.C", 5, 500), NOW),
    ]
    findings = service.reconcile_account(
        1,
        "REAL",
        service.normalize_funds(funds(80000, 8000, 88000)),
        current,
        [],
        previous,
        prev_pos,
        tolerances={
            "abs": Decimal("1"),
            "rel": Decimal("0.005"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    by_kind = {f["kind"]: f for f in findings}
    swing = by_kind["cash_swing"]["detail"]
    assert swing == {
        "previous_cash": 100000.0,
        "cash": 80000.0,
        "delta": -20000.0,
        "threshold": 10000.0,
    }
    change = by_kind["position_change"]["detail"]
    assert change["added"] == [{"code": "US.C", "qty": 5.0}]
    assert change["removed"] == [{"code": "US.B", "qty": 10.0}]
    assert change["changed"] == [
        {"code": "US.A", "previous_qty": 100.0, "current_qty": 150.0, "delta": 50.0}
    ]


def test_filled_sell_without_position_change_is_a_finding():
    previous = {
        "snapshot_id": 1,
        "observed_at": NOW - timedelta(hours=2),
        "cash": Decimal("1000"),
        "total_assets": Decimal("6000"),
        "market_val": Decimal("5000"),
    }
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(hours=2))
    ]
    cur_pos = [service.normalize_position(pos("US.A", 100, 5000), NOW)]
    filled_sell = service.normalize_order(
        1,
        "SIMULATE",
        order("o1", "US.A", "SELL", 10, 10, updated="2026-12-30 01:30:00"),
        NOW,
    )
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        cur_pos,
        [filled_sell],
        previous,
        prev_pos,
        tolerances={
            "abs": Decimal("1"),
            "rel": Decimal("0.005"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    mismatch = [f for f in findings if f["kind"] == "order_position_mismatch"]
    assert len(mismatch) == 1
    detail = mismatch[0]["detail"]
    assert detail["code"] == "US.A"
    assert detail["expected_delta"] == -10.0
    assert detail["observed_delta"] == 0.0
    assert detail["orders"][0]["order_id"] == "o1"
    assert mismatch[0]["severity"] == "warning"


def test_filled_order_matching_position_change_has_no_mismatch():
    previous = {
        "snapshot_id": 1,
        "observed_at": NOW - timedelta(hours=2),
        "cash": Decimal("1000"),
        "total_assets": Decimal("6000"),
        "market_val": Decimal("5000"),
    }
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(hours=2))
    ]
    cur_pos = [service.normalize_position(pos("US.A", 90, 4500), NOW)]
    filled_sell = service.normalize_order(
        1,
        "SIMULATE",
        order("o1", "US.A", "SELL", 10, 10, updated="2026-12-30 01:30:00"),
        NOW,
    )
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 4500, 5500)),
        cur_pos,
        [filled_sell],
        previous,
        prev_pos,
        tolerances={
            "abs": Decimal("1"),
            "rel": Decimal("0.005"),
            "cash_swing_abs": Decimal("10000"),
        },
    )
    assert [f for f in findings if f["kind"] == "order_position_mismatch"] == []


# --- sync ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_upserts_accounts_orders_and_is_idempotent():
    accounts = [
        acc(90000002, "SIMULATE", ["US"], "STOCK_AND_OPTION"),
        acc(90000003, "REAL", ["HK", "US"]),
    ]
    adapter = FakeAdapter(
        accounts,
        funds={
            (90000002, "SIMULATE"): funds(29693.191, 750848.355, 780541.546),
            (90000003, "REAL"): funds(7196.59, 70367.839, 77564.429),
        },
        positions={
            (90000002, "SIMULATE"): [pos("US.AAPL", 10, 3437.2)],
            (90000003, "REAL"): [pos("HK.00700", 100, 34820.0)],
        },
        orders={
            (90000002, "SIMULATE"): [
                order("7001", "US.AAPL", "BUY", 10, 10, "SUBMITTED")
            ],
        },
        history={
            (90000002, "SIMULATE"): [
                order("7000", "US.SPY", "SELL", 5, 5, "FILLED_ALL", remark="key-1")
            ],
        },
    )
    db = FakeDb()
    first = await service.sync_ledger(adapter, now=NOW, db_module=db)
    second = await service.sync_ledger(
        adapter, now=NOW + timedelta(minutes=5), db_module=db
    )

    assert first["status"] == second["status"] == "succeeded"
    assert first["counts"]["accounts"] == 2
    assert first["counts"]["snapshots"] == 2
    assert first["counts"]["positions"] == 2
    assert first["counts"]["orders"] == 2
    # upserts: two accounts, two orders despite two syncs; snapshots append.
    assert len(db.accounts) == 2
    assert len(db.orders) == 2
    assert len(db.snapshots) == 4
    stored = db.orders[(90000002, "SIMULATE", "7000")]
    assert stored["status"] == "FILLED_ALL"
    assert stored["remark"] == stored["idempotency_key"] == "key-1"
    # Only the SIMULATE account has orders; its history window is 30 days.
    history_call = [c for c in adapter.calls if c[0] == "order_history"][0]
    assert history_call[4] == "2026-11-30"
    assert history_call[5] == "2026-12-30"


@pytest.mark.asyncio
async def test_sync_records_account_and_scope_errors_without_aborting_others():
    accounts = [acc(90000001, "SIMULATE", ["US"]), acc(90000004, "SIMULATE", ["HK"])]
    adapter = FakeAdapter(
        accounts,
        funds={
            (90000001, "SIMULATE"): funds(1000, 5000, 6000),
            (90000004, "SIMULATE"): funds(2000, 3000, 5000),
        },
        positions={(90000001, "SIMULATE"): [pos("US.A", 1, 5000)]},
        fail={
            ("positions", 90000001, "SIMULATE"): FutuAdapterError(
                "unsupported", "sim unsupported"
            )
        },
    )
    db = FakeDb()
    result = await service.sync_ledger(adapter, now=NOW, db_module=db)

    assert result["status"] == "partial"
    assert result["counts"]["snapshots"] == 2
    assert any(
        e["acc_id"] == 90000001
        and e["scope"] == "positions:US"
        and e["code"] == "unsupported"
        for e in result["errors"]
    )
    statuses = {(a["acc_id"], a["status"]) for a in result["accounts"]}
    assert statuses == {(90000001, "partial"), (90000004, "ok")}
    # The snapshot for the failed-positions account is still written, with none.
    snap = next(s for s in db.snapshots if s["acc_id"] == 90000001)
    assert [p for p in db.positions if p["snapshot_id"] == snap["snapshot_id"]] == []


@pytest.mark.asyncio
async def test_sync_list_accounts_failure_records_failed_run():
    adapter = FakeAdapter(
        [], {}, fail={"list_accounts": FutuAdapterError("sdk_missing", "no futu")}
    )
    db = FakeDb()
    result = await service.sync_ledger(adapter, now=NOW, db_module=db)
    assert result["status"] == "failed"
    assert result["errors"][0]["scope"] == "accounts"
    assert result["errors"][0]["code"] == "sdk_missing"
    assert db.runs[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_second_sync_produces_recon_findings_against_previous_snapshot():
    accounts = [acc(90000005, "SIMULATE", ["US"])]
    base = FakeAdapter(
        accounts,
        funds={(90000005, "SIMULATE"): funds(100000, 5000, 105000)},
        positions={(90000005, "SIMULATE"): [pos("US.A", 100, 5000)]},
    )
    db = FakeDb()
    await service.sync_ledger(base, now=NOW, db_module=db)

    later = NOW + timedelta(hours=1)
    changed = FakeAdapter(
        accounts,
        funds={(90000005, "SIMULATE"): funds(50000, 5000, 55000)},
        positions={(90000005, "SIMULATE"): [pos("US.A", 100, 5000)]},
        orders={
            (90000005, "SIMULATE"): [
                order("9", "US.A", "SELL", 10, 10, updated="2026-12-30 02:30:00")
            ]
        },
    )
    result = await service.sync_ledger(changed, now=later, db_module=db)
    kinds = {f["kind"] for f in db.findings}
    assert "cash_swing" in kinds
    assert "order_position_mismatch" in kinds
    assert result["counts"]["findings"] == len(db.findings)
    assert result["status"] == "succeeded"


# --- API routes ------------------------------------------------------------


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user_id] = lambda: "test-user-123"
    return app


@pytest.mark.asyncio
async def test_ledger_routes_read_service_data(api_app, monkeypatch):
    snap = {
        "snapshot_id": 1,
        "run_id": 1,
        "acc_id": 90000001,
        "trd_env": "SIMULATE",
        "observed_at": NOW,
        "cash": Decimal("1000"),
        "total_assets": Decimal("6000"),
        "market_val": Decimal("5000"),
        "currency": "USD",
        "raw": {},
    }
    position = {
        "position_id": 1,
        "snapshot_id": 1,
        "acc_id": 90000001,
        "trd_env": "SIMULATE",
        "code": "US.A",
        "qty": Decimal("100"),
        "can_sell_qty": Decimal("100"),
        "cost_price": Decimal("10"),
        "market_val": Decimal("5000"),
        "nominal_price": Decimal("50"),
        "currency": "USD",
        "as_of": NOW,
        "raw": {},
    }
    order = {
        "acc_id": 90000001,
        "trd_env": "SIMULATE",
        "order_id": "7",
        "code": "US.A",
        "side": "BUY",
        "order_type": "NORMAL",
        "qty": Decimal("1"),
        "price": Decimal("10"),
        "status": "FILLED_ALL",
        "filled_qty": Decimal("1"),
        "avg_price": Decimal("10"),
        "created_at": NOW,
        "updated_at": NOW,
        "remark": "k",
        "idempotency_key": "k",
        "raw": {},
        "last_seen_at": NOW,
    }
    account = {
        "acc_id": 90000001,
        "trd_env": "SIMULATE",
        "acc_type": "MARGIN",
        "markets": ["US"],
        "sim_acc_type": "STOCK_AND_OPTION",
        "raw": {},
        "first_seen": NOW,
        "last_seen": NOW,
    }
    finding = {
        "finding_id": 1,
        "run_id": 1,
        "acc_id": 90000001,
        "trd_env": "SIMULATE",
        "kind": "cash_swing",
        "severity": "warning",
        "detail": {"delta": -10.0},
        "created_at": NOW,
    }
    monkeypatch.setattr(service, "list_accounts", AsyncMock(return_value=[account]))
    monkeypatch.setattr(service, "latest_snapshot", AsyncMock(return_value=snap))
    monkeypatch.setattr(
        service, "latest_positions", AsyncMock(return_value=(1, [position]))
    )
    monkeypatch.setattr(service, "list_orders", AsyncMock(return_value=[order]))
    monkeypatch.setattr(
        service,
        "list_sync_runs",
        AsyncMock(
            return_value=[
                {
                    "run_id": 1,
                    "started_at": NOW,
                    "finished_at": NOW,
                    "status": "succeeded",
                    "accounts": [],
                    "counts": {"accounts": 1},
                    "errors": [],
                }
            ]
        ),
    )
    monkeypatch.setattr(service, "list_findings", AsyncMock(return_value=[finding]))
    monkeypatch.setattr(
        service,
        "sync_ledger",
        AsyncMock(
            return_value={
                "run_id": 2,
                "status": "succeeded",
                "counts": {"accounts": 1},
                "errors": [],
                "accounts": [],
            }
        ),
    )

    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/ledger/accounts")).json()["accounts"][0][
            "acc_id"
        ] == 90000001
        snap_body = (
            await client.get(
                "/api/v1/ledger/accounts/90000001/snapshot?trd_env=SIMULATE"
            )
        ).json()
        assert snap_body["snapshot_id"] == 1 and snap_body["cash"] == 1000.0
        positions = (
            await client.get("/api/v1/ledger/accounts/90000001/positions")
        ).json()
        assert positions["snapshot_id"] == 1
        assert positions["positions"][0]["qty"] == 100.0
        orders = (
            await client.get("/api/v1/ledger/accounts/90000001/orders?trd_env=SIMULATE")
        ).json()
        assert orders["orders"][0]["order_id"] == "7"
        runs = (await client.get("/api/v1/ledger/sync-runs?limit=5")).json()
        assert runs["runs"][0]["run_id"] == 1
        findings = (
            await client.get("/api/v1/ledger/findings?acc_id=90000001&kind=cash_swing")
        ).json()
        assert findings["findings"][0]["kind"] == "cash_swing"
        synced = await client.post("/api/v1/ledger/sync")
        assert synced.status_code == 200
        assert synced.json()["run_id"] == 2
        call = service.list_findings.await_args.kwargs
        assert call["acc_id"] == 90000001 and call["kind"] == "cash_swing"


@pytest.mark.asyncio
async def test_snapshot_and_positions_are_404_when_account_has_no_snapshot(
    api_app, monkeypatch
):
    monkeypatch.setattr(service, "latest_snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "latest_positions", AsyncMock(return_value=(None, [])))
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (
            await client.get("/api/v1/ledger/accounts/42/snapshot")
        ).status_code == 404
        assert (
            await client.get("/api/v1/ledger/accounts/42/positions")
        ).status_code == 404

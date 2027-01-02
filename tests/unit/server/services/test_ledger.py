"""Unit tests for the broker account ledger: owner scoping, sync lock and
failure/orphan handling, upsert/idempotency, policy-driven reconciliation
findings (incremental fills, no timezone cutoff) and the /api/v1/ledger routes.

The database module is replaced by an in-memory fake with the same function
contract as ``database/ledger.py``; the OpenD adapter is a fake too.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from mcp_servers.futu_opend.adapter import FutuAdapterError
from src.server.app.ledger import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import ledger as service

NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
OWNER = "owner-a"
OTHER = "owner-b"
TOL = {
    "snapshot_abs_tolerance": Decimal("1"),
    "snapshot_rel_tolerance": Decimal("0"),
    "cash_swing_abs": Decimal("10000"),
    "order_qty_epsilon": Decimal("0.000001"),
}


class FakeDb:
    def __init__(self) -> None:
        self.accounts: dict[tuple[str, int, str], dict] = {}
        self.snapshots: list[dict] = []
        self.positions: list[dict] = []
        self.orders: dict[tuple[str, int, str, str], dict] = {}
        self.runs: list[dict] = []
        self.findings: list[dict] = []
        self.locks: set[str] = set()
        self.fail_on: str | None = None
        self._run_id = self._snapshot_id = self._finding_id = 0

    def _maybe_fail(self, name: str) -> None:
        if self.fail_on == name:
            raise RuntimeError(f"{name} failed")

    @asynccontextmanager
    async def sync_lock(self, owner_id):
        if owner_id in self.locks:
            yield False
            return
        self.locks.add(owner_id)
        try:
            yield True
        finally:
            self.locks.discard(owner_id)

    async def recover_orphaned_runs(self, owner_id, *, at):
        count = 0
        for row in self.runs:
            if row["owner_id"] == owner_id and row["status"] == "running":
                row.update(
                    finished_at=at,
                    status="failed",
                    errors=row["errors"]
                    + [
                        {
                            "acc_id": None,
                            "trd_env": None,
                            "scope": "sync",
                            "code": "orphaned",
                            "message": "previous sync ended without finishing",
                        }
                    ],
                )
                count += 1
        return count

    async def start_sync_run(self, owner_id, started_at):
        self._maybe_fail("start_sync_run")
        self._run_id += 1
        self.runs.append(
            {
                "run_id": self._run_id,
                "owner_id": owner_id,
                "started_at": started_at,
                "finished_at": None,
                "status": "running",
                "accounts": [],
                "counts": {},
                "errors": [],
            }
        )
        return self._run_id

    async def finish_sync_run(
        self, owner_id, run_id, *, finished_at, status, accounts, counts, errors
    ):
        row = next(
            r for r in self.runs if r["run_id"] == run_id and r["owner_id"] == owner_id
        )
        row.update(
            finished_at=finished_at,
            status=status,
            accounts=accounts,
            counts=counts,
            errors=errors,
        )

    async def upsert_accounts(self, owner_id, accounts, seen_at):
        for a in accounts:
            key = (owner_id, a["acc_id"], a["trd_env"])
            existing = self.accounts.get(key)
            self.accounts[key] = {
                **a,
                "owner_id": owner_id,
                "first_seen": existing["first_seen"] if existing else seen_at,
                "last_seen": seen_at,
            }

    async def latest_snapshot(self, owner_id, acc_id, trd_env=None):
        rows = [
            s
            for s in self.snapshots
            if s["owner_id"] == owner_id
            and s["acc_id"] == acc_id
            and (trd_env is None or s["trd_env"] == trd_env)
        ]
        if not rows:
            return None
        return max(rows, key=lambda s: (s["observed_at"], s["snapshot_id"]))

    async def account_belongs_to_other_owner(self, owner_id, acc_id, trd_env=None):
        other = [a for a in self.accounts.values() if a["acc_id"] == acc_id]
        own = [
            a
            for a in other
            if a["owner_id"] == owner_id
            and (trd_env is None or a["trd_env"] == trd_env)
        ]
        return bool(other) and not own

    async def list_snapshot_positions(self, owner_id, snapshot_id):
        return [
            p
            for p in self.positions
            if p["owner_id"] == owner_id and p["snapshot_id"] == snapshot_id
        ]

    async def previous_order_fills(self, owner_id, acc_id, trd_env):
        return {
            o["order_id"]: o["filled_qty"] or Decimal("0")
            for (o_owner, a, e, _), o in self.orders.items()
            if o_owner == owner_id and a == acc_id and e == trd_env
        }

    async def record_account_sync(
        self,
        *,
        owner_id,
        run_id,
        acc_id,
        trd_env,
        observed_at,
        funds,
        positions,
        orders,
        findings,
    ):
        self._maybe_fail("record_account_sync")
        self._snapshot_id += 1
        snapshot_id = self._snapshot_id
        self.snapshots.append(
            {
                "snapshot_id": snapshot_id,
                "owner_id": owner_id,
                "run_id": run_id,
                "acc_id": acc_id,
                "trd_env": trd_env,
                "observed_at": observed_at,
                **funds,
            }
        )
        for p in positions:
            self.positions.append(
                {
                    "position_id": len(self.positions) + 1,
                    "snapshot_id": snapshot_id,
                    "owner_id": owner_id,
                    "acc_id": acc_id,
                    "trd_env": trd_env,
                    **p,
                }
            )
        for o in orders:
            self.orders[(owner_id, acc_id, trd_env, o["order_id"])] = {
                "owner_id": owner_id,
                "acc_id": acc_id,
                "trd_env": trd_env,
                **o,
            }
        for f in findings:
            self._finding_id += 1
            self.findings.append(
                {
                    "finding_id": self._finding_id,
                    "owner_id": owner_id,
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

    async def list_accounts(self, owner_id):
        return [a for a in self.accounts.values() if a["owner_id"] == owner_id]

    async def list_orders(self, owner_id, acc_id, trd_env=None, limit=200):
        return [
            o
            for (o_owner, a, e, _), o in self.orders.items()
            if o_owner == owner_id and a == acc_id and (trd_env is None or e == trd_env)
        ][:limit]

    async def list_sync_runs(self, owner_id, limit=20):
        return [r for r in reversed(self.runs) if r["owner_id"] == owner_id][:limit]

    async def list_findings(
        self,
        owner_id,
        *,
        run_id=None,
        acc_id=None,
        trd_env=None,
        kind=None,
        severity=None,
        limit=100,
    ):
        return [
            f
            for f in self.findings
            if f["owner_id"] == owner_id
            and (run_id is None or f["run_id"] == run_id)
            and (acc_id is None or f["acc_id"] == acc_id)
            and (trd_env is None or f["trd_env"] == trd_env)
            and (kind is None or f["kind"] == kind)
            and (severity is None or f["severity"] == severity)
        ][:limit]


class FakeAdapter:
    def __init__(
        self,
        accounts,
        funds,
        positions=None,
        orders=None,
        history=None,
        fail=None,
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


def funds(cash, market_val, total, currency="USD"):
    return {
        "cash": cash,
        "total_assets": total,
        "market_val": market_val,
        "currency": currency,
    }


def pos(code, qty, market_val, currency="USD"):
    return {
        "code": code,
        "qty": qty,
        "can_sell_qty": qty,
        "cost_price": 10.0,
        "market_val": market_val,
        "nominal_price": 10.0,
        "currency": currency,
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


def prev_snapshot(observed_at=None, cash="100000", total="105000", mv="5000"):
    return {
        "snapshot_id": 1,
        "observed_at": observed_at or NOW - timedelta(hours=1),
        "cash": Decimal(cash),
        "total_assets": Decimal(total),
        "market_val": Decimal(mv),
    }


@pytest.mark.asyncio
async def test_load_recon_policy_reads_active_private_assets(monkeypatch):
    newest = {
        "asset_id": "a-new",
        "kind": "policy",
        "version": {
            "version_no": 2,
            "structured": {
                "snapshot_abs_tolerance": 2.5,
                "snapshot_rel_tolerance": "NaN",
                "cash_swing_abs": "500",
                "order_qty_epsilon": "not-a-number",
            },
        },
    }
    older = {
        "asset_id": "a-old",
        "kind": "parameter",
        "structured": {
            "snapshot_abs_tolerance": 1,
            "snapshot_rel_tolerance": 0.01,
            "cash_swing_abs": 99999,
        },
    }
    active = AsyncMock(return_value=[newest, older])
    monkeypatch.setattr("src.server.services.private_assets.active_policies", active)

    record = AsyncMock()
    monkeypatch.setattr("src.server.services.private_assets.record_usage", record)
    policy = await service.load_recon_policy(OWNER, as_of=NOW)
    record.assert_awaited_once_with(
        OWNER, "a-new", version_no=2, used_by="ledger:recon"
    )

    assert policy == {
        "snapshot_abs_tolerance": Decimal("2.5"),
        "snapshot_rel_tolerance": Decimal("0.01"),
        "cash_swing_abs": Decimal("500"),
    }
    assert active.await_args.kwargs["scope"] == {"ledger": "recon"}
    assert active.await_args.kwargs["as_of"] == NOW
    assert active.await_args.args[0] == OWNER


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
        tolerances=TOL,
    )
    assert findings == []


def test_same_snapshot_mismatches_record_market_val_total_and_tolerance():
    tol = {
        "snapshot_abs_tolerance": Decimal("10"),
        "snapshot_rel_tolerance": Decimal("0.01"),
    }
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 7000)),
        [service.normalize_position(pos("US.A", 100, 4000), NOW)],
        [],
        None,
        [],
        tolerances=tol,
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


def test_no_policy_means_no_threshold_findings():
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 999999)),
        [service.normalize_position(pos("US.A", 100, 1), NOW)],
        [],
        prev_snapshot(),
        [service.normalize_position(pos("US.A", 100, 1), NOW)],
        tolerances=None,
    )
    assert findings == []


def test_cross_currency_positions_skip_market_value_check_with_info_finding():
    findings = service.reconcile_account(
        1,
        "REAL",
        service.normalize_funds(funds(7196.68, 70399.2128, 77595.8971, currency="HKD")),
        [service.normalize_position(pos("US.AAPL", 10, 70399.21, currency="USD"), NOW)],
        [],
        None,
        [],
        tolerances=TOL,
    )
    assert [f["kind"] for f in findings] == ["cross_currency_positions"]
    assert findings[0]["severity"] == "info"
    assert findings[0]["detail"]["snapshot_currency"] == "HKD"
    assert findings[0]["detail"]["position_currencies"] == ["USD"]


def test_previous_snapshot_cash_swing_and_position_change():
    previous = prev_snapshot(cash="100000", total="200000", mv="100000")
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
        tolerances=TOL,
    )
    by_kind = {f["kind"]: f for f in findings}
    assert by_kind["cash_swing"]["detail"] == {
        "previous_cash": 100000.0,
        "cash": 80000.0,
        "delta": -20000.0,
        "tolerance": 10000.0,
    }
    change = by_kind["position_change"]["detail"]
    assert change["added"] == [{"code": "US.C", "qty": 5.0}]
    assert change["removed"] == [{"code": "US.B", "qty": 10.0}]
    assert change["changed"] == [
        {"code": "US.A", "previous_qty": 100.0, "current_qty": 150.0, "delta": 50.0}
    ]


def test_filled_sell_without_position_change_is_a_finding():
    previous = prev_snapshot()
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(hours=1))
    ]
    cur_pos = [service.normalize_position(pos("US.A", 100, 5000), NOW)]
    filled_sell = service.normalize_order(
        1, "SIMULATE", order("o1", "US.A", "SELL", 10, 10), NOW
    )
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        cur_pos,
        [filled_sell],
        previous,
        prev_pos,
        previous_filled={},
        tolerances=TOL,
    )
    mismatch = [f for f in findings if f["kind"] == "order_position_mismatch"]
    assert len(mismatch) == 1
    detail = mismatch[0]["detail"]
    assert detail["code"] == "US.A"
    assert detail["expected_delta"] == -10.0
    assert detail["observed_delta"] == 0.0
    assert detail["orders"][0]["order_id"] == "o1"
    assert detail["orders"][0]["filled_qty_delta"] == 10.0
    assert detail["tolerance"] == {"qty_epsilon": 1e-06}


def test_cumulative_filled_uses_only_delta_since_previous_sync():
    previous = prev_snapshot()
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(hours=1))
    ]
    cur_pos = [service.normalize_position(pos("US.A", 95, 4750), NOW)]
    partially_filled = service.normalize_order(
        1, "SIMULATE", order("o1", "US.A", "SELL", 20, 10), NOW
    )
    findings = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 4750, 5750)),
        cur_pos,
        [partially_filled],
        previous,
        prev_pos,
        previous_filled={"o1": Decimal("5")},
        tolerances=TOL,
    )
    assert [f for f in findings if f["kind"] == "order_position_mismatch"] == []

    cur_unchanged = [service.normalize_position(pos("US.A", 100, 5000), NOW)]
    mismatch = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        cur_unchanged,
        [partially_filled],
        previous,
        prev_pos,
        previous_filled={"o1": Decimal("5")},
        tolerances=TOL,
    )
    detail = [f for f in mismatch if f["kind"] == "order_position_mismatch"][0][
        "detail"
    ]
    assert detail["expected_delta"] == -5.0  # not the cumulative -10


def test_order_reconciliation_ignores_timestamps_and_orders_need_policy():
    previous = prev_snapshot()
    prev_pos = [
        service.normalize_position(pos("US.A", 100, 5000), NOW - timedelta(hours=1))
    ]
    cur_pos = [service.normalize_position(pos("US.A", 100, 5000), NOW)]
    # Timestamp older than the previous snapshot: still counted, because the
    # filled delta is compared with stored quantities, not timestamps.
    old = service.normalize_order(
        1,
        "SIMULATE",
        order("o1", "US.A", "SELL", 10, 10, updated="2020-01-01 00:00:00"),
        NOW,
    )
    found = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        cur_pos,
        [old],
        previous,
        prev_pos,
        previous_filled={},
        tolerances=TOL,
    )
    assert any(f["kind"] == "order_position_mismatch" for f in found)
    no_policy = service.reconcile_account(
        1,
        "SIMULATE",
        service.normalize_funds(funds(1000, 5000, 6000)),
        cur_pos,
        [old],
        previous,
        prev_pos,
        previous_filled={},
        tolerances={},
    )
    assert [f for f in no_policy if f["kind"] == "order_position_mismatch"] == []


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
    first = await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
    second = await service.sync_ledger(
        OWNER, adapter, now=NOW + timedelta(minutes=5), db_module=db, policy={}
    )

    assert first["status"] == second["status"] == "succeeded"
    assert first["counts"]["accounts"] == 2
    assert first["counts"]["snapshots"] == 2
    assert first["counts"]["positions"] == 2
    assert first["counts"]["orders"] == 2
    assert len(db.accounts) == 2
    assert len(db.orders) == 2
    assert len(db.snapshots) == 4
    stored = db.orders[(OWNER, 90000002, "SIMULATE", "7000")]
    assert stored["status"] == "FILLED_ALL"
    assert stored["remark"] == stored["idempotency_key"] == "key-1"
    # All markets reported by the account are queried (no local whitelist).
    markets = {c[3] for c in adapter.calls if c[0] == "positions"}
    assert markets == {"US", "HK"}
    history_call = [c for c in adapter.calls if c[0] == "order_history"][0]
    # 02:00 UTC is still the previous trading date in New York.
    assert history_call[4] == "2026-11-29"
    assert history_call[5] == "2026-12-29"


@pytest.mark.asyncio
async def test_account_without_reported_markets_queries_unfiltered_and_reports_none():
    accounts = [acc(90000006, "SIMULATE", [])]
    adapter = FakeAdapter(
        accounts,
        funds={(90000006, "SIMULATE"): funds(1000, 5000, 6000)},
        positions={(90000006, "SIMULATE"): [pos("US.A", 1, 5000)]},
    )
    db = FakeDb()
    result = await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
    assert result["status"] == "succeeded"
    assert result["accounts"][0]["markets"] == []
    assert {c[3] for c in adapter.calls if c[0] == "account_info"} == {
        service.NO_MARKET_FILTER
    }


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
    result = await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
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
    snap = next(s for s in db.snapshots if s["acc_id"] == 90000001)
    assert [p for p in db.positions if p["snapshot_id"] == snap["snapshot_id"]] == []


@pytest.mark.asyncio
async def test_sync_list_accounts_failure_records_failed_run():
    adapter = FakeAdapter(
        [], {}, fail={"list_accounts": FutuAdapterError("sdk_missing", "no futu")}
    )
    db = FakeDb()
    result = await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
    assert result["status"] == "failed"
    assert result["errors"][0]["scope"] == "accounts"
    assert result["errors"][0]["code"] == "sdk_missing"
    assert db.runs[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_second_sync_uses_policy_thresholds_for_recon_findings():
    accounts = [acc(90000005, "SIMULATE", ["US"])]
    base = FakeAdapter(
        accounts,
        funds={(90000005, "SIMULATE"): funds(100000, 5000, 105000)},
        positions={(90000005, "SIMULATE"): [pos("US.A", 100, 5000)]},
    )
    db = FakeDb()
    await service.sync_ledger(OWNER, base, now=NOW, db_module=db, policy=TOL)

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
    result = await service.sync_ledger(
        OWNER, changed, now=later, db_module=db, policy=TOL
    )
    kinds = {f["kind"] for f in db.findings}
    assert "cash_swing" in kinds
    assert "order_position_mismatch" in kinds
    assert result["counts"]["findings"] == len(db.findings)
    assert result["status"] == "succeeded"


@pytest.mark.asyncio
async def test_concurrent_sync_is_rejected_while_owner_lock_is_held():
    fake = FakeAdapter([], {})
    db = FakeDb()
    async with db.sync_lock(OWNER) as acquired:
        assert acquired
        with pytest.raises(service.SyncInProgress):
            await service.sync_ledger(OWNER, fake, now=NOW, db_module=db, policy={})
    assert fake.calls == []
    assert db.runs == []


@pytest.mark.asyncio
async def test_unexpected_exception_marks_run_failed_and_records_error():
    accounts = [acc(90000001, "SIMULATE", ["US"])]
    adapter = FakeAdapter(
        accounts, funds={(90000001, "SIMULATE"): funds(1000, 5000, 6000)}
    )
    db = FakeDb()
    db.fail_on = "record_account_sync"
    with pytest.raises(RuntimeError, match="record_account_sync failed"):
        await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
    run = db.runs[0]
    assert run["status"] == "failed"
    assert run["finished_at"] is not None
    assert run["errors"][-1]["scope"] == "sync"
    assert run["errors"][-1]["code"] == "RuntimeError"
    assert "record_account_sync failed" in run["errors"][-1]["message"]


@pytest.mark.asyncio
async def test_orphaned_running_run_is_recovered_before_new_sync():
    db = FakeDb()
    db.runs.append(
        {
            "run_id": 99,
            "owner_id": OWNER,
            "started_at": NOW - timedelta(hours=1),
            "finished_at": None,
            "status": "running",
            "accounts": [],
            "counts": {},
            "errors": [],
        }
    )
    db.runs.append(
        {
            "run_id": 98,
            "owner_id": OTHER,
            "started_at": NOW - timedelta(hours=1),
            "finished_at": None,
            "status": "running",
            "accounts": [],
            "counts": {},
            "errors": [],
        }
    )
    adapter = FakeAdapter([], {})
    result = await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})
    assert result["status"] == "succeeded"
    orphan = next(r for r in db.runs if r["run_id"] == 99)
    assert orphan["status"] == "failed"
    assert orphan["errors"][-1]["code"] == "orphaned"
    # Another owner's run is untouched by this owner's recovery.
    assert next(r for r in db.runs if r["run_id"] == 98)["status"] == "running"


@pytest.mark.asyncio
async def test_accounts_and_reads_are_scoped_to_owner():
    accounts = [acc(90000001, "SIMULATE", ["US"])]
    adapter = FakeAdapter(
        accounts,
        funds={(90000001, "SIMULATE"): funds(1000, 5000, 6000)},
        positions={(90000001, "SIMULATE"): [pos("US.A", 1, 5000)]},
    )
    db = FakeDb()
    await service.sync_ledger(OWNER, adapter, now=NOW, db_module=db, policy={})

    assert [a["acc_id"] for a in await service.list_accounts(OWNER, db)] == [90000001]
    assert await service.list_accounts(OTHER, db) == []
    assert (await service.latest_snapshot(OWNER, 90000001, db_module=db))[
        "snapshot_id"
    ] == 1
    with pytest.raises(service.LedgerForbidden):
        await service.latest_snapshot(OTHER, 90000001, db_module=db)
    with pytest.raises(service.LedgerForbidden):
        await service.latest_positions(OTHER, 90000001, db_module=db)
    with pytest.raises(service.LedgerForbidden):
        await service.list_orders(OTHER, 90000001, db_module=db)
    # A mismatched trd_env on another owner's account is still forbidden.
    with pytest.raises(service.LedgerForbidden):
        await service.latest_snapshot(OTHER, 90000001, "REAL", db_module=db)
    with pytest.raises(service.LedgerForbidden):
        await service.list_orders(OTHER, 90000001, "REAL", db_module=db)
    # Unknown account is not-found (None / empty), not forbidden.
    assert await service.latest_snapshot(OTHER, 123, db_module=db) is None
    assert await service.list_orders(OTHER, 123, db_module=db) == []


# --- API routes ------------------------------------------------------------


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


@pytest.mark.asyncio
async def test_ledger_routes_read_service_data_scoped_to_owner(api_app, monkeypatch):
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
        ] == "90000001"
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

    for call in (
        service.list_accounts,
        service.list_sync_runs,
        service.sync_ledger,
    ):
        assert call.await_args.args[0] == OWNER
    assert service.latest_snapshot.await_args.args[0] == OWNER
    assert service.list_orders.await_args.args[0] == OWNER
    assert service.list_findings.await_args.kwargs["acc_id"] == 90000001
    assert service.list_findings.await_args.kwargs["kind"] == "cash_swing"
    assert service.list_findings.await_args.args[0] == OWNER


@pytest.mark.asyncio
async def test_non_owner_and_tokens_are_refused(api_app, monkeypatch):
    monkeypatch.setattr(
        service, "latest_snapshot", AsyncMock(side_effect=service.LedgerForbidden())
    )
    monkeypatch.setattr(service, "latest_positions", AsyncMock(return_value=(None, [])))
    monkeypatch.setattr(service, "sync_ledger", AsyncMock())

    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (
            await client.get("/api/v1/ledger/accounts/42/snapshot")
        ).status_code == 403
        assert (
            await client.get("/api/v1/ledger/accounts/42/positions")
        ).status_code == 404

    # A computer token (not the owner's session) may not trigger a sync.
    api_app.dependency_overrides[get_principal] = lambda: _principal(OWNER, "computer")
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        refused = await client.post("/api/v1/ledger/sync")
        assert refused.status_code == 403
    service.sync_ledger.assert_not_awaited()


@pytest.mark.asyncio
async def test_sync_conflict_returns_409(api_app, monkeypatch):
    monkeypatch.setattr(
        service, "sync_ledger", AsyncMock(side_effect=service.SyncInProgress(OWNER))
    )
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        resp = await client.post("/api/v1/ledger/sync")
    assert resp.status_code == 409
    assert resp.json()["detail"]["type"] == "sync_in_progress"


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


def test_exchange_time_and_large_account_id():
    from src.server.models.ledger import OrderOut

    for code, hour in [("HK.00700", 2), ("US.AAPL", 15)]:
        row = service.normalize_order(
            1,
            "REAL",
            {"code": code, "order_id": "B", "updated_time": "2026-12-30 10:00:00"},
            NOW,
        )
        assert row["updated_at"] == NOW.replace(hour=hour)
    model = OrderOut(acc_id=123456789012345679, trd_env="REAL", **row)
    assert model.model_dump(mode="json")["acc_id"] == "123456789012345679"


@pytest.mark.asyncio
async def test_failed_market_keeps_last_success_with_original_time():
    db = FakeDb()
    key = (42, "SIMULATE")
    api = FakeAdapter([acc(*key, ["HK", "US"])], {key: funds(5, 5, 10)})
    api.positions = lambda *a, **kw: [pos(a[2] + ".A", 1, 5)]
    await service.sync_ledger(OWNER, api, now=NOW, db_module=db, policy={})

    def partial(account, env, market, **kwargs):
        if market == "HK":
            raise OSError("offline")
        return []

    api.positions = partial
    result = await service.sync_ledger(
        OWNER, api, now=NOW + timedelta(days=1), db_module=db, policy={}
    )
    rows = await db.list_snapshot_positions(OWNER, result["accounts"][0]["snapshot_id"])
    assert [(r["code"], r["as_of"]) for r in rows] == [("HK.A", NOW)]


def test_missing_snapshot_currency_does_not_mix_positions():
    rows = [
        service.normalize_position(pos(code, 1, 50, currency=currency), NOW)
        for code, currency in [("US.A", "USD"), ("HK.1", "HKD")]
    ]
    snapshot = service.normalize_funds(funds(10, 20, 30))
    snapshot["currency"] = None
    findings = service.reconcile_account(
        1, "SIMULATE", snapshot, rows, [], None, [], tolerances=TOL
    )
    assert [f["kind"] for f in findings] == ["cross_currency_positions"]

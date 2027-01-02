"""Autopilot: config, rotation -> allocation -> qty, policy verdicts, order
state machine, idempotency, REAL safety guard, exits, owner isolation, API.

All data is synthetic; the database modules are replaced by in-memory fakes
with the same contract, the policy loader is faked, and the broker adapter is
a mock that never reaches OpenD.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.server.app.autopilot import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import autopilot as service
from src.server.services import paper_trials as paper_service
from src.packs.finance.validation.fees import compute_fee
from src.server.services import policy_evaluator, private_assets, rotation as rotation_service

pytestmark = pytest.mark.pack("finance")

OWNER = "owner-a"
OTHER = "owner-b"
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
AS_OF = date(2026, 1, 10)

ROTATION_CONFIG = {
    "universe": {"markets": ["US"], "min_price": 1.0, "min_turnover": 1000.0},
    "factors": {
        "momentum": {"window": 3, "weight": 0.5},
        "trend": {"window": 3, "weight": 0.3},
        "volatility": {"window": 3, "weight": 0.1},
        "volume_ratio": {"window": 3, "weight": 0.1},
    },
    "selection": {
        "max_positions": 1,
        "enter_rank": 1,
        "exit_rank": 2,
        "min_score": 0.0,
    },
}

ALLOCATION_CONFIG = {
    "reserve_pct": 0.20,
    "per_position_max_pct": 0.25,
    "strategies": [
        {
            "name": "trend",
            "weight": 1,
            "max_weight": 1.0,
            "enabled": True,
            "max_positions": 2,
        }
    ],
}

CONFIG = {
    "enabled": True,
    "trd_env": "SIMULATE",
    "account_id": "90000001",
    "symbols": ["AAA.US", "BBB.US", "CCC.US"],
    "total_capital": 1000.0,
    "lot_size": {"US": 10},
    "order_type": "NORMAL",
    "days": 90,
    "rotation_config": ROTATION_CONFIG,
    "allocation_config": ALLOCATION_CONFIG,
}


def make_bars(closes: list[float], start: date = date(2026, 1, 5)) -> list[dict]:
    return [
        {
            "time_key": (start + timedelta(days=i)).isoformat(),
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1_000_000.0,
        }
        for i, close in enumerate(closes)
    ]


def snapshot(code: str, last_price: float = 10.0, turnover: float = 5000.0) -> dict:
    return {
        "code": code,
        "last_price": last_price,
        "turnover": turnover,
        "as_of": "2026-01-09T21:00:00+00:00",
    }


def universe():
    """AAA ranks first; all three pass the filter on AS_OF."""
    closes = {
        "AAA.US": [10.0, 11.0, 12.0, 13.0, 14.0],
        "BBB.US": [10.0, 10.2, 10.4, 10.6, 10.8],
        "CCC.US": [10.0, 10.0, 10.0, 10.0, 10.0],
    }
    bars = {code: make_bars(c) for code, c in closes.items()}
    snaps = [snapshot(code, last_price=10.0) for code in closes]
    return snaps, bars


class FakeRotationDb:
    """In-memory stand-in for ``src.server.database.rotation``."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.items: dict[str, list[dict]] = {}

    async def create_run(self, owner_id: str, **fields) -> dict:
        run_id = str(uuid.uuid4())
        items = [dict(item) for item in fields.pop("items")]
        for item in items:
            item.setdefault("id", str(uuid.uuid4()))
            item["run_id"] = run_id
        run = {"id": run_id, "owner_id": owner_id, "created_at": NOW, **fields}
        self.runs[run_id] = run
        self.items[run_id] = items
        return {**run, "items": items}


class FakeAutopilotDb:
    """In-memory stand-in for ``src.server.database.autopilot``."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.ledger = AsyncMock()
        self.ledger.latest_snapshot.return_value = {
            "snapshot_id": 1,
            "observed_at": datetime(2026, 1, 9, 21, tzinfo=UTC),
            "cash": 1000,
            "currency": "USD",
            "raw": {"frozen_cash": 0},
        }
        self.ledger.list_snapshot_positions.return_value = []

    async def create_run(self, owner_id: str, *, trigger: str) -> dict:
        run_id = str(uuid.uuid4())
        row = {
            "id": run_id,
            "owner_id": owner_id,
            "trigger": trigger,
            "started_at": NOW,
            "finished_at": None,
            "status": "running",
            "summary": {},
            "error": None,
        }
        self.runs[run_id] = row
        return dict(row)

    async def finish_run(
        self, owner_id, run_id, *, status, summary, error, finished_at
    ) -> dict | None:
        row = self.runs.get(run_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        row.update(
            status=status,
            summary=summary,
            error=error,
            finished_at=finished_at,
        )
        return dict(row)

    async def list_runs(self, owner_id: str, *, limit: int = 100) -> list[dict]:
        rows = [dict(r) for r in self.runs.values() if r["owner_id"] == owner_id]
        rows.sort(key=lambda r: r["started_at"], reverse=True)
        return rows[:limit]

    async def create_order(
        self,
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
        **fields,
    ) -> dict:
        row = {
            **fields,
            "id": order_id,
            "owner_id": owner_id,
            "run_id": run_id,
            "symbol": symbol,
            "market": market,
            "side": side,
            "qty": qty,
            "dealt_qty": 0,
            "price": price,
            "order_type": order_type,
            "trd_env": trd_env,
            "account_id": account_id,
            "action": action,
            "state": state,
            "policy_verdict": {},
            "futu_order_id": None,
            "error": None,
            "idempotency_key": idempotency_key,
            "paper_recorded_at": None,
            "paper_skipped_at": None,
            "created_at": created_at,
            "updated_at": created_at,
            "decided_at": None,
            "submitted_at": None,
        }
        self.orders[order_id] = row
        return dict(row)

    async def get_order(self, owner_id: str, order_id: str) -> dict | None:
        row = self.orders.get(order_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return dict(row)

    async def order_owner(self, order_id: str) -> str | None:
        row = self.orders.get(order_id)
        return row["owner_id"] if row else None

    async def blocking_order(
        self, owner_id: str, symbol: str, *, states, account_id, trd_env, side=None
    ) -> dict | None:
        rows = [
            r
            for r in self.orders.values()
            if r["owner_id"] == owner_id
            and r["account_id"] == account_id
            and r["trd_env"] == trd_env
            and r["symbol"] == symbol
            and r["state"] in states
            and (side is None or r["side"] == side)
        ]
        return dict(rows[-1]) if rows else None

    async def latest_filled_buy_times(
        self, owner_id: str, account_id, trd_env
    ) -> dict[str, datetime]:
        out: dict[str, datetime] = {}
        for row in self.orders.values():
            if (
                row["owner_id"] != owner_id
                or row["account_id"] != account_id
                or row["trd_env"] != trd_env
                or row["side"] != "BUY"
            ):
                continue
            at = row.get("filled_at")
            if at is not None and (row["symbol"] not in out or at > out[row["symbol"]]):
                out[row["symbol"]] = at
        return out

    async def orders_in_states(self, owner_id, states):
        return [
            dict(row) for row in self.orders.values()
            if row["owner_id"] == owner_id and row["state"] in states
        ]

    async def reprice_orders(self, owner_id, account_id, trd_env):
        return [
            r.copy()
            for r in self.orders.values()
            if r["owner_id"] == owner_id
            and r["account_id"] == account_id
            and r["trd_env"] == trd_env
            and r["side"] == "SELL"
            and r.get("futu_order_id")
            and (
                r["state"] == "submitted"
                or (r["state"] in ("cancelled", "filled") and r.get("reprice_pending"))
            )
        ]

    async def filled_orders_unrecorded(self, owner_id: str) -> list[dict]:
        return [
            dict(row)
            for row in self.orders.values()
            if row["owner_id"] == owner_id
            and row["trd_env"] == "SIMULATE"
            and row.get("dealt_qty", 0) > row.get("paper_recorded_qty", 0)
            and row.get("paper_skipped_at") is None
        ]

    async def list_orders(
        self, owner_id: str, *, state: str | None = None, limit: int = 100
    ) -> list[dict]:
        rows = [
            dict(r)
            for r in self.orders.values()
            if r["owner_id"] == owner_id and (state is None or r["state"] == state)
        ]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows[:limit]

    @asynccontextmanager
    async def paper_transaction(self, owner_id, order):
        yield None, await self.get_order(owner_id, order["id"])

    async def update_order(
        self, owner_id: str, order_id: str, *, from_states, values, conn=None
    ) -> dict | None:
        row = self.orders.get(order_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        if row["state"] not in from_states:
            return None
        row.update(values)
        row["updated_at"] = NOW
        return dict(row)


class FakePaperLedger:
    """In-memory stand-in for ``src.server.database.paper_trials``."""

    def __init__(self) -> None:
        self.trials: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.trades: dict[str, dict] = {}

    def _owned(self, owner_id: str, trial_id: str) -> dict | None:
        row = self.trials.get(trial_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return row

    async def create_trial(self, owner_id: str, conn=None, **fields) -> dict:
        row = {
            "id": str(uuid.uuid4()),
            "owner_id": owner_id,
            "state": "running",
            "ended_at": None,
            "created_at": fields["started_at"],
            "updated_at": fields["started_at"],
            **fields,
        }
        self.trials[row["id"]] = row
        return dict(row)

    async def get_trial(self, owner_id: str, trial_id: str, conn=None) -> dict | None:
        row = self._owned(owner_id, trial_id)
        return dict(row) if row else None

    async def trial_owner(self, trial_id: str, conn=None) -> str | None:
        row = self.trials.get(trial_id)
        return row["owner_id"] if row else None

    async def list_trials(
        self, owner_id: str, *, state: str | None = None, limit: int = 100
    ) -> list[dict]:
        rows = [
            dict(r)
            for r in self.trials.values()
            if r["owner_id"] == owner_id and (state is None or r["state"] == state)
        ]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows[:limit]

    async def latest_trial_by_template(
        self,
        owner_id: str,
        template: str,
        *,
        state: str | None = None,
        account_id=None,
        conn=None,
    ) -> dict | None:
        rows = [
            dict(r)
            for r in self.trials.values()
            if r["owner_id"] == owner_id
            and r.get("template") == template
            and (account_id is None or r.get("account_id") == account_id)
            and (state is None or r["state"] == state)
        ]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return rows[0] if rows else None

    async def create_position(
        self, owner_id: str, trial_id: str, conn=None, **fields
    ) -> dict | None:
        if self._owned(owner_id, trial_id) is None:
            return None
        at = fields.pop("at")
        row = {
            "id": str(uuid.uuid4()),
            "paper_trial_id": trial_id,
            "status": "open",
            "exit_price": None,
            "exit_time": None,
            "net_return": None,
            "updated_at": at,
            **fields,
        }
        self.positions[row["id"]] = row
        return dict(row)

    async def get_position(
        self, owner_id: str, trial_id: str, position_id: str, conn=None
    ) -> dict | None:
        row = self.positions.get(position_id)
        if row is None or row["paper_trial_id"] != trial_id:
            return None
        if self._owned(owner_id, trial_id) is None:
            return None
        return dict(row)

    async def list_positions(
        self, owner_id: str, trial_id: str, *, status: str | None = None, conn=None
    ) -> list[dict]:
        if self._owned(owner_id, trial_id) is None:
            return []
        rows = [
            dict(p)
            for p in self.positions.values()
            if p["paper_trial_id"] == trial_id
            and (status is None or p["status"] == status)
        ]
        rows.sort(key=lambda p: (p["entry_time"], p["id"]))
        return rows

    async def list_trades(self, owner_id: str, trial_id: str) -> list[dict]:
        if self._owned(owner_id, trial_id) is None:
            return []
        rows = [dict(t) for t in self.trades.values() if t["paper_trial_id"] == trial_id]
        rows.sort(key=lambda t: (t["exit_time"], t["id"]))
        return rows

    async def close_position(
        self, owner_id: str, trial_id: str, position_id: str, **fields
    ) -> dict | None:
        position = self.positions.get(position_id)
        if position is None or position["paper_trial_id"] != trial_id:
            return None
        if self._owned(owner_id, trial_id) is None or position["status"] != "open":
            return None
        at = fields.pop("at")
        qty = float(fields.pop("qty"))
        if qty < position["qty"]:
            position["fees"] *= 1 - qty / position["qty"]
            position["qty"] -= qty
        else:
            position.update(
                status="closed",
                exit_price=fields["exit_price"],
                exit_time=fields["exit_time"],
                net_return=fields["net_return"],
                updated_at=at,
            )
        trade = {
            "id": str(uuid.uuid4()),
            "paper_trial_id": trial_id,
            "symbol": position["symbol"],
            "market": position["market"],
            "side": position["side"],
            "qty": qty,
            "entry_price": position["entry_price"],
            **fields,
        }
        self.trades[trade["id"]] = trade
        return {"position": dict(position), "trade": dict(trade)}


class FakeAdapter:
    """Mock broker: records place_order/orders calls, never dials OpenD."""

    def __init__(
        self,
        *,
        result: dict | None = None,
        error: Exception | None = None,
        broker_orders: list[dict] | None = None,
    ):
        self.calls: list[dict] = []
        self.order_queries: list[dict] = []
        self.result = result or {
            "orders": [{"order_id": "FUTU-1"}],
            "deduplicated": False,
        }
        self.error = error
        self.broker_orders = list(broker_orders or [])
        self.history_rows: list[dict] | dict[tuple[str, str], list[dict]] = []
        self.history_calls: list[dict] = []
        self.history_errors: dict[tuple[str, str], Exception] = {}
        self.place_errors: list[Exception] = []

    def list_accounts(self):
        return [{"acc_id": i, "trd_env": "SIMULATE"} for i in (90000001, 90000002)]

    def place_order(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        if self.place_errors:
            raise self.place_errors.pop(0)
        if self.error is not None:
            raise self.error
        return self.result

    def orders(self, account_id, trd_env, market, **kwargs) -> list[dict]:
        self.order_queries.append(
            {
                "account_id": account_id,
                "trd_env": trd_env,
                "market": market,
                **kwargs,
            }
        )
        return list(self.broker_orders)

    def order_history(self, account_id, trd_env, market, **kwargs) -> list[dict]:
        key = (str(account_id), market)
        self.history_calls.append(
            {
                "account_id": account_id,
                "trd_env": trd_env,
                "market": market,
                **kwargs,
            }
        )
        if key in self.history_errors:
            raise self.history_errors[key]
        if isinstance(self.history_rows, dict):
            return list(self.history_rows.get(key, []))
        return list(self.history_rows)


def policy_asset(effect: str, *, priority: int = 0, scope=None, reason: str = "") -> dict:
    return {
        "asset_id": "policy-" + effect,
        "scope": scope or {},
        "version": {
            "version_no": 1,
            "structured": {"effect": effect, "priority": priority, "reason": reason},
        },
    }


@pytest.fixture
def env(monkeypatch):
    db = FakeAutopilotDb()
    rotation_db = FakeRotationDb()
    paper_db = FakePaperLedger()
    policies: list[dict] = []
    monkeypatch.setattr(service, "_db", lambda: db)
    monkeypatch.setattr(rotation_service, "_db", lambda: rotation_db)
    monkeypatch.setattr(paper_service, "_db", lambda: paper_db)

    async def fake_policies(owner_id: str, as_of):
        return list(policies)

    async def no_risk_assets(owner_id: str, **kwargs):
        return []

    monkeypatch.setattr(policy_evaluator, "_load_policies", fake_policies)
    monkeypatch.setattr(private_assets, "record_usage", AsyncMock())
    # No risk limits asset unless a test provides one.
    monkeypatch.setattr(private_assets, "active_policies", no_risk_assets)
    return {
        "db": db,
        "rotation_db": rotation_db,
        "paper_db": paper_db,
        "policies": policies,
    }


# -- config -----------------------------------------------------------------


def test_validate_config_normalizes_and_rejects_bad_shapes():
    cfg = service.validate_config(CONFIG)
    assert cfg["trd_env"] == "SIMULATE"
    assert cfg["order_type"] == "NORMAL"
    assert cfg["days"] == 90
    assert cfg["holdings"] == {}

    for required in ("trd_env", "order_type", "days"):
        without = {k: v for k, v in CONFIG.items() if k != required}
        with pytest.raises(service.AutopilotInvalid, match=required):
            service.validate_config(without)
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "unknown_key": 1})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({k: v for k, v in CONFIG.items() if k != "account_id"})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "trd_env": "MOCK"})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "account_id": "not-an-int"})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "symbols": []})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "lot_size": {"US": 0}})
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "total_capital": 0})
    assert cfg["risk"] is None
    assert service.validate_config({**CONFIG, "risk": {"stop_pct": 0.05}})["risk"] == {
        "stop_pct": 0.05
    }
    for bad_risk in (
        {},
        {"stop_pct": 0},
        {"stop_pct": 1},
        {"stop_pct": "0.05"},
        {"stop_pct": 0.05, "extra": 1},
    ):
        with pytest.raises(service.AutopilotInvalid):
            service.validate_config({**CONFIG, "risk": bad_risk})


@pytest.mark.asyncio
async def test_missing_config_is_clear_error(monkeypatch):
    async def none(owner_id, **kwargs):
        return []

    monkeypatch.setattr(private_assets, "active_policies", none)
    with pytest.raises(service.AutopilotConfigMissing) as err:
        await service.load_config(OWNER)
    assert "autopilot" in str(err.value)
    assert str(service.CONFIG_SCOPE) in str(err.value)


@pytest.mark.asyncio
async def test_load_config_reads_private_asset(monkeypatch):
    seen = {}

    async def active(owner_id, **kwargs):
        seen.update(owner_id=owner_id, scope=kwargs.get("scope"))
        return [{"structured": CONFIG}]

    monkeypatch.setattr(private_assets, "active_policies", active)
    cfg = await service.load_config(OWNER)
    assert seen == {"owner_id": OWNER, "scope": {"autopilot": "config"}}
    assert cfg["trd_env"] == "SIMULATE"


# -- cycle ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_enabled_false_records_skipped_run(env):
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[],
        bars_by_code={},
        as_of=AS_OF,
        config={**CONFIG, "enabled": False},
        adapter=adapter,
    )
    assert result["run"]["status"] == "done"
    assert result["summary"]["skipped"] is True
    assert result["orders"] == []
    assert env["db"].orders == {}
    assert env["rotation_db"].runs == {}
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_enter_rounds_qty_with_allocation_budget_and_submits_once(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert result["run"]["status"] == "done"
    # total 1000, reserve 20% -> deployable 800, per_position_cap = min(250, 800/2)=250
    assert result["summary"]["allocation"]["per_position_budget"] == 250.0
    assert result["summary"]["allocation"]["strategies"][0]["per_position_cap"] == 250.0
    # floor(250 / 10 / 10) * 10 = 20 shares (lot 10)
    orders = result["orders"]
    assert len(orders) == 1
    order = orders[0]
    assert order["symbol"] == "AAA.US"
    assert order["side"] == "BUY"
    assert order["action"] == "enter"
    assert order["market"] == "US"
    assert float(order["qty"]) == 20.0
    assert order["price"] == 10.0
    assert order["state"] == "submitted"
    assert order["futu_order_id"] == "FUTU-1"
    assert order["idempotency_key"] == order["id"]

    assert len(adapter.calls) == 1
    call = adapter.calls[0]
    assert call["account_id"] == 90000001
    assert call["trd_env"] == "SIMULATE"
    assert call["market"] == "US"
    assert call["code"] == "AAA.US"
    assert call["trd_side"] == "BUY"
    assert call["qty"] == 20.0
    assert call["price"] == 10.0
    assert call["order_type"] == "NORMAL"
    assert call["idempotency_key"] == order["id"]

    # Same order cannot be submitted again: no second adapter call.
    with pytest.raises(service.AutopilotConflict):
        await service.submit_order(order["id"], OWNER, adapter=adapter, db_module=env["db"])
    assert len(adapter.calls) == 1
    assert env["db"].orders[order["id"]]["state"] == "submitted"


@pytest.mark.asyncio
async def test_dry_run_records_non_blocking_state_without_placing(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=CONFIG,
        place=False,
        adapter=adapter,
    )
    assert result["orders"][0]["state"] == "dry_run"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_dry_run_twice_then_real_run_still_places_order(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    for _ in range(2):
        dry = await service.sync_cycle(
            OWNER,
            snapshots=snaps,
            bars_by_code=bars,
            as_of=AS_OF,
            config=CONFIG,
            place=False,
            adapter=adapter,
        )
        assert [o["state"] for o in dry["orders"]] == ["dry_run"]
    assert adapter.calls == []

    real = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=CONFIG,
        place=True,
        adapter=adapter,
    )
    assert [o["state"] for o in real["orders"]] == ["submitted"]
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_require_approval_then_approve_submits_and_owner_isolation(env):
    env["policies"].append(policy_asset("require_approval", reason="confirm trade"))
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "awaiting_approval"
    assert adapter.calls == []

    with pytest.raises(service.AutopilotForbidden):
        await service.approve_order(order["id"], OTHER, adapter=adapter, db_module=env["db"])
    with pytest.raises(service.AutopilotForbidden):
        await service.reject_order(order["id"], OTHER, db_module=env["db"])
    assert adapter.calls == []

    approved = await service.approve_order(
        order["id"], OWNER, adapter=adapter, db_module=env["db"]
    )
    assert approved["state"] == "submitted"
    assert approved["futu_order_id"] == "FUTU-1"
    assert len(adapter.calls) == 1
    # Already submitted: another approve or submit is a conflict, no resend.
    with pytest.raises(service.AutopilotConflict):
        await service.approve_order(order["id"], OWNER, adapter=adapter, db_module=env["db"])
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_reject_order_from_awaiting(env):
    env["policies"].append(policy_asset("require_approval"))
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    rejected = await service.reject_order(order["id"], OWNER, db_module=env["db"])
    assert rejected["state"] == "rejected"
    assert rejected["decided_at"] is not None
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_deny_marks_order_denied_with_reason(env):
    env["policies"].append(policy_asset("deny", reason="no trading today"))
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "denied"
    assert "no trading today" in order["error"]
    assert order["policy_verdict"]["verdict"] == "deny"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_policy_read_error_fails_closed(env, monkeypatch):
    async def broken(owner_id, as_of):
        raise policy_evaluator.PolicyEvaluationError("policy store down")

    monkeypatch.setattr(policy_evaluator, "_load_policies", broken)
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "denied"
    assert "policy store down" in order["error"]
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_adapter_failure_marks_failed_without_resubmit(env):
    snaps, bars = universe()
    adapter = FakeAdapter(error=RuntimeError("opend down"))
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "failed"
    assert "opend down" in order["error"]
    assert len(adapter.calls) == 1
    with pytest.raises(service.AutopilotConflict):
        await service.submit_order(order["id"], OWNER, adapter=adapter, db_module=env["db"])
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_deduped_adapter_result_marks_deduped(env):
    snaps, bars = universe()
    adapter = FakeAdapter(
        result={
            "orders": [{"order_id": "OLD-7", "remark": "x"}],
            "deduplicated": True,
        }
    )
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "deduped"
    assert order["futu_order_id"] == "OLD-7"


@pytest.mark.asyncio
async def test_real_is_read_only_even_with_unlock(env, monkeypatch):
    monkeypatch.delenv("FUTU_TRADE_UNLOCK_PASSWORD_MD5", raising=False)
    snaps, bars = universe()
    adapter = FakeAdapter()
    real_config = {**CONFIG, "trd_env": "REAL"}
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=real_config, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "failed"
    assert "SIMULATE" in order["error"]
    assert adapter.calls == []

    monkeypatch.setenv("FUTU_TRADE_UNLOCK_PASSWORD_MD5", "a" * 32)
    submitted = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=real_config, adapter=adapter,
    )
    assert submitted["orders"][0]["state"] == "failed"
    assert not adapter.calls


@pytest.mark.asyncio
async def test_exit_uses_holdings_capped_by_lot_after_valid_elimination(env):
    snaps, bars = universe()
    snaps[0]["bid_price"] = 9.9
    snaps.append({**snapshot("ZZZ.US", last_price=5.0, turnover=500), "bid_price": 0})
    bars["ZZZ.US"] = make_bars([9, 8, 7, 6, 5])
    cfg = {
        **CONFIG,
        "symbols": ["AAA.US", "BBB.US", "CCC.US", "ZZZ.US"],
        "holdings": {"ZZZ.US": 25},
    }
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=cfg, adapter=adapter
    )
    by_symbol = {o["symbol"]: o for o in result["orders"]}
    assert by_symbol["AAA.US"]["side"] == "BUY"
    assert by_symbol["AAA.US"]["price"] == 10.0
    assert float(by_symbol["AAA.US"]["qty"]) == 20.0
    exit_order = by_symbol["ZZZ.US"]
    assert exit_order["action"] == "exit"
    assert exit_order["side"] == "SELL"
    # floor(25 / 10) * 10 = 20, never above the 25-share holding
    assert float(exit_order["qty"]) == 20.0
    assert exit_order["price"] == 5.0
    assert len(adapter.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides,place,cancel_error,should_cancel",
    [
        ({}, True, None, True),
        ({"price": 6.155}, True, None, False),
        ({"side": "BUY", "action": "enter"}, True, None, True),
        ({"account_id": "90000002"}, True, None, False),
        ({"trd_env": "REAL"}, True, None, False),
        ({"state": "deduped"}, True, None, False),
        ({"futu_order_id": None}, True, None, False),
        ({"symbol": "MISSING.US"}, True, None, False),
        ({}, True, RuntimeError("cancel failed"), True),
        ({}, False, None, False),
    ],
)
async def test_reprice_resting_exit(
    env, overrides, place, cancel_error, should_cancel, monkeypatch
):
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 12, 30, 16, tzinfo=UTC))
    snaps, bars = universe()
    snaps.append({**snapshot("ZZZ.US", last_price=6.16), "bid_price": 6.155})
    bars["ZZZ.US"] = []
    cfg = {
        **CONFIG,
        "symbols": [*CONFIG["symbols"], "ZZZ.US"],
        "holdings": {"ZZZ.US": 18000},
    }
    old = _order_row(
        owner_id=OWNER, symbol="ZZZ.US", side="SELL", action="exit", qty=18000,
        state="submitted", price=6.17, futu_order_id="7588844",
    )
    old.update(overrides)
    env["db"].orders[old["id"]] = old
    before = old.copy()
    adapter = FakeAdapter()
    adapter.cancel_order = Mock(side_effect=cancel_error)
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=cfg,
        adapter=adapter, place=place,
    )
    assert result["run"]["status"] == "done"
    if should_cancel:
        adapter.cancel_order.assert_called_once_with(
            90000001, "SIMULATE", "US", order_id="7588844"
        )
    else:
        adapter.cancel_order.assert_not_called()
    sells = [call for call in adapter.calls if call["trd_side"] == "SELL"]
    if should_cancel and not cancel_error:
        assert old["state"] == "cancelling" and not sells
        assert old["state"] in service.BLOCKING_STATES
    elif cancel_error:
        assert "cancel failed" in old["error"] and not sells
    else:
        assert old == before


@pytest.mark.asyncio
async def test_small_budget_skips_enter_with_reason(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config={**CONFIG, "total_capital": 100.0},
        adapter=adapter,
    )
    # budget = min(0.25*100=25, 80/2=40) = 25 -> floor(25/10/10)=0 lots
    assert result["orders"] == []
    assert result["summary"]["skipped_intents"][0]["symbol"] == "AAA.US"
    assert "0 lots" in result["summary"]["skipped_intents"][0]["reason"]
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_rotation_failure_marks_run_failed(env, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("rotation store down")

    monkeypatch.setattr(rotation_service, "run_rotation", broken)
    snaps, bars = universe()
    with pytest.raises(RuntimeError, match="rotation store down"):
        await service.sync_cycle(
            OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG
        )
    failed = list(env["db"].runs.values())
    assert len(failed) == 1
    assert failed[0]["status"] == "failed"
    assert "rotation store down" in failed[0]["error"]
    assert env["db"].orders == {}


# -- API --------------------------------------------------------------------


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


def _order_row(**overrides):
    row = {
        "id": "11111111-1111-1111-1111-111111111111",
        "run_id": "22222222-2222-2222-2222-222222222222",
        "symbol": "AAA.US",
        "market": "US",
        "side": "BUY",
        "qty": 20.0,
        "price": 10.0,
        "order_type": "NORMAL",
        "trd_env": "SIMULATE",
        "account_id": "90000001",
        "action": "enter",
        "state": "awaiting_approval",
        "policy_verdict": {"verdict": "require_approval"},
        "futu_order_id": None,
        "error": None,
        "idempotency_key": "11111111-1111-1111-1111-111111111111",
        "created_at": NOW,
        "updated_at": NOW,
        "decided_at": None,
        "submitted_at": None,
    }
    row.update(overrides)
    return row


def _run_row(**overrides):
    row = {
        "id": "33333333-3333-3333-3333-333333333333",
        "trigger": "cli",
        "started_at": NOW,
        "finished_at": NOW,
        "status": "done",
        "summary": {"skipped": False, "orders": []},
        "error": None,
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_api_config_runs_orders_and_decisions(api_app, monkeypatch):
    cfg = service.validate_config(CONFIG)
    monkeypatch.setattr(service, "load_config", AsyncMock(return_value=cfg))
    run = _run_row()
    order = _order_row(dealt_qty=3)
    monkeypatch.setattr(service, "list_runs", AsyncMock(return_value=[run]))
    monkeypatch.setattr(service, "list_orders", AsyncMock(return_value=[order]))
    monkeypatch.setattr(
        service,
        "approve_order",
        AsyncMock(return_value={**order, "state": "submitted", "futu_order_id": "FUTU-1"}),
    )
    monkeypatch.setattr(
        service, "reject_order", AsyncMock(return_value={**order, "state": "rejected"})
    )
    monkeypatch.setattr(
        service,
        "reconcile_order",
        AsyncMock(
            return_value={
                **order,
                "state": "submitted",
                "futu_order_id": "FUTU-1",
            }
        ),
    )

    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        config_resp = await client.get("/api/v1/autopilot/config")
        assert config_resp.status_code == 200
        body = config_resp.json()
        assert body["trd_env"] == "SIMULATE"
        assert body["account_id"] == "****0001"  # masked, 8 digits -> 4 stars + last 4

        runs = await client.get("/api/v1/autopilot/runs")
        assert runs.status_code == 200
        assert runs.json()["runs"][0]["id"] == run["id"]

        orders = await client.get("/api/v1/autopilot/orders", params={"state": "awaiting_approval"})
        assert orders.status_code == 200
        assert orders.json()["orders"][0]["dealt_qty"] == 3
        assert orders.json()["orders"][0]["state"] == "awaiting_approval"
        assert orders.json()["orders"][0]["account_id"] == "****0001"
        assert service.list_orders.await_args.kwargs["state"] == "awaiting_approval"
        assert service.list_orders.await_args.args[0] == OWNER

        approved = await client.post(f"/api/v1/autopilot/orders/{order['id']}/approve")
        assert approved.status_code == 200
        assert approved.json()["state"] == "submitted"
        assert approved.json()["account_id"] == "****0001"
        assert service.approve_order.await_args.args[1] == OWNER

        rejected = await client.post(f"/api/v1/autopilot/orders/{order['id']}/reject")
        assert rejected.status_code == 200
        assert rejected.json()["state"] == "rejected"
        assert service.reject_order.await_args.args[1] == OWNER

        reconciled = await client.post(
            f"/api/v1/autopilot/orders/{order['id']}/reconcile"
        )
        assert reconciled.status_code == 200
        assert reconciled.json()["state"] == "submitted"
        assert reconciled.json()["account_id"] == "****0001"
        assert service.reconcile_order.await_args.args == (order["id"], OWNER)


@pytest.mark.asyncio
async def test_api_maps_errors_and_requires_session(monkeypatch):
    order_id = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(
        service, "approve_order", AsyncMock(side_effect=service.AutopilotForbidden())
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        forbidden = await client.post(f"/api/v1/autopilot/orders/{order_id}/approve")
        assert forbidden.status_code == 403
        assert forbidden.json()["detail"]["type"] == "forbidden"

    monkeypatch.setattr(
        service,
        "load_config",
        AsyncMock(side_effect=service.AutopilotConfigMissing("no active autopilot config")),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        missing = await client.get("/api/v1/autopilot/config")
        assert missing.status_code == 422
        assert missing.json()["detail"]["type"] == "config_missing"

    token_app = FastAPI()
    token_app.include_router(router)
    token_app.dependency_overrides[get_principal] = lambda: _principal(auth="token")
    async with AsyncClient(
        transport=ASGITransport(app=token_app), base_url="http://test"
    ) as client:
        assert (
            await client.post(f"/api/v1/autopilot/orders/{order_id}/approve")
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/autopilot/orders/{order_id}/reject")
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/autopilot/orders/{order_id}/reconcile")
        ).status_code == 403


@pytest.mark.asyncio
async def test_owner_scoped_listing_and_not_found(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order_id = result["orders"][0]["id"]
    assert await service.list_orders(OTHER, db_module=env["db"]) == []
    assert await service.list_runs(OTHER, db_module=env["db"]) == []
    with pytest.raises(service.AutopilotNotFound):
        await service.submit_order(str(uuid.uuid4()), OWNER, adapter=adapter, db_module=env["db"])
    with pytest.raises(service.AutopilotNotFound):
        await service.approve_order("not-a-uuid", OWNER, adapter=adapter, db_module=env["db"])
    with pytest.raises(service.AutopilotInvalid):
        await service.list_orders(OWNER, state="bogus", db_module=env["db"])
    assert [o["id"] for o in await service.list_orders(OWNER, state="submitted", db_module=env["db"])] == [order_id]


# -- review follow-ups: policy convention, duplicate guard, outcome_unknown --


@pytest.mark.asyncio
async def test_scoped_policy_matches_convention_keys(env):
    # Policy assets written per policy_evaluator's convention: scope keys
    # action="order.place", account=<account_id>, tool="place_order".
    env["policies"].append(
        policy_asset(
            "deny",
            scope={
                "action": "order.place",
                "account": "90000001",
                "tool": "place_order",
                "symbol": "AAA.US",
            },
            reason="scoped block",
        )
    )
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "denied"
    assert "scoped block" in order["error"]
    assert order["policy_verdict"]["matched"][0]["effect"] == "deny"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_scoped_require_approval_matches_account_and_tool(env):
    env["policies"].append(
        policy_asset(
            "require_approval",
            scope={"account": "90000001", "tool": "place_order"},
            reason="confirm per order",
        )
    )
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "awaiting_approval"
    assert any(
        "confirm per order" in reason
        for reason in order["policy_verdict"].get("reasons", [])
    )
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_scope_for_another_account_does_not_match_and_uncovered_allows(env):
    # Allow-by-default: a policy scoped to a different account does not match,
    # and autopilot adds no "no policy => deny" rule of its own.
    env["policies"].append(
        policy_asset("deny", scope={"account": "other-account"}, reason="elsewhere")
    )
    snaps, bars = universe()
    adapter = FakeAdapter()
    adapter.result.update(requested_at=NOW.isoformat(), returned_at=NOW.isoformat())
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert result["orders"][0]["state"] == "submitted"
    assert result["summary"]["outcome_counts"]["submitted"] == 1
    assert result["summary"]["orders"][0]["requested_at"] == NOW.isoformat()
    assert (
        result["orders"][0]["policy_verdict"]["broker_timing"]["returned_at"]
        == NOW.isoformat()
    )
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_second_cycle_does_not_duplicate_enter_order(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    first = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert first["orders"][0]["state"] == "submitted"
    assert len(adapter.calls) == 1

    second = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert second["orders"] == []
    assert any(
        item["symbol"] == "AAA.US" and "existing order" in item["reason"]
        for item in second["summary"]["skipped_intents"]
    )
    assert len(env["db"].orders) == 1
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("rotate", [False, True])
async def test_stale_buy_waits_for_cancellation_before_reusing_cash(env, monkeypatch, rotate):
    monkeypatch.setattr(service, "_regular_session", lambda market: True)
    snaps, bars = universe()
    api = FakeAdapter()
    api.cancel_order = Mock()
    args = dict(snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=api)
    first = await service.sync_cycle(OWNER, **args)
    old = env["db"].orders[first["orders"][0]["id"]]
    assert (old["price"], old["qty"]) == (10, 20)
    if rotate:
        bars["AAA.US"], bars["BBB.US"] = bars["BBB.US"], bars["AAA.US"]
        env["db"].ledger.latest_snapshot.return_value["cash"] = 400
    else:
        snaps[0]["ask_price"] = 13

    waiting = await service.sync_cycle(OWNER, **args)
    api.cancel_order.assert_called_once_with(90000001, "SIMULATE", "US", order_id="FUTU-1")
    assert old["state"] == "cancelling" and not waiting["orders"]
    assert waiting["summary"]["cancelled_buys"] == [{
        "order_id": old["id"],
        "symbol": "AAA.US",
        "reason": "inactive_buy" if rotate else "price_increased",
    }]
    assert waiting["summary"]["allocation"]["strategies"][0]["pending"] == 200

    result = await service.sync_cycle(
        OWNER, **args, broker_orders=[_fill_row("FUTU-1", "CANCELLED_ALL", 0)]
    )
    assert old["state"] == "cancelled"
    plan = result["summary"]["allocation"]
    assert plan["frozen"] == plan["strategies"][0]["pending"] == 0
    expected = ("BBB.US", 10, 20) if rotate else ("AAA.US", 13, 10)
    assert [(c["code"], c["price"], c["qty"]) for c in api.calls[1:]] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, error, state",
    [
        ("dry_run", None, "submitted"),
        ("closed", None, "submitted"),
        ("missing_id", None, "submitted"),
        ("unsupported", None, "submitted"),
        ("unchanged", None, "submitted"),
        ("unknown", TimeoutError("timeout"), "cancelling"),
        ("rejected", ValueError("rejected"), "submitted"),
    ],
)
async def test_buy_cancel_guards_and_failures(env, monkeypatch, case, error, state):
    monkeypatch.setattr(service, "_regular_session", lambda market: case != "closed")
    snaps, bars = universe()
    api = FakeAdapter()
    args = dict(snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=api)
    first = await service.sync_cycle(OWNER, **args)
    old = env["db"].orders[first["orders"][0]["id"]]
    if case == "missing_id":
        old["futu_order_id"] = None
    cancel = Mock(side_effect=error)
    if case != "unsupported":
        api.cancel_order = cancel
    snaps[0]["ask_price"] = 10 if case == "unchanged" else 11
    result = await service.sync_cycle(OWNER, **args, place=case != "dry_run")
    assert result["run"]["status"] == "done"
    assert old["state"] == state and len(api.calls) == 1
    assert "cancelled_buys" not in result["summary"]
    if error:
        cancel.assert_called_once()
        assert str(error) in old["error"] == result["summary"]["cancel_errors"][0]["error"]
    else:
        cancel.assert_not_called()


@pytest.mark.asyncio
async def test_awaiting_order_also_blocks_next_cycle(env):
    env["policies"].append(policy_asset("require_approval"))
    snaps, bars = universe()
    adapter = FakeAdapter()
    first = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert first["orders"][0]["state"] == "awaiting_approval"
    second = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert second["orders"] == []
    assert len(env["db"].orders) == 1
    approved = await service.approve_order(
        first["orders"][0]["id"], OWNER, adapter=adapter, db_module=env["db"]
    )
    assert approved["state"] == "submitted"
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_submitted_buy_does_not_block_exit_sell(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    first = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    buy = first["orders"][0]
    assert (buy["side"], buy["action"], buy["state"]) == ("BUY", "enter", "submitted")

    # A complete declining series puts the held name below the exit rank.
    bars2 = {**bars, "AAA.US": make_bars([14, 13, 12, 11, 10])}
    sell_config = {**CONFIG, "holdings": {"AAA.US": 20}}
    second = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars2,
        as_of=AS_OF,
        config=sell_config,
        adapter=adapter,
    )
    sells = [o for o in second["orders"] if o["symbol"] == "AAA.US"]
    assert len(sells) == 1
    sell = sells[0]
    assert (sell["side"], sell["action"], sell["state"]) == ("SELL", "exit", "submitted")
    assert float(sell["qty"]) == 20.0
    sell_calls = [c for c in adapter.calls if c["code"] == "AAA.US" and c["trd_side"] == "SELL"]
    assert len(sell_calls) == 1
    assert sell_calls[0]["qty"] == 20.0
    assert sell_calls[0]["idempotency_key"] == sell["id"]

    # A second exit cycle is blocked by the open SELL, not by the old BUY.
    third = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars2,
        as_of=AS_OF,
        config=sell_config,
        adapter=adapter,
    )
    assert third["orders"] == []
    assert any(
        item["symbol"] == "AAA.US"
        and item["action"] == "exit"
        and "existing order" in item["reason"]
        for item in third["summary"]["skipped_intents"]
    )
    assert len([c for c in adapter.calls if c["trd_side"] == "SELL"]) == 1


@pytest.mark.asyncio
async def test_outcome_unknown_blocks_new_orders_and_reconciles(env):
    from mcp_servers.futu_opend.adapter import FutuAdapterError

    snaps, bars = universe()
    adapter = FakeAdapter(error=FutuAdapterError("outcome_unknown", "write timeout"))
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order = result["orders"][0]
    assert order["state"] == "outcome_unknown"
    assert "write timeout" in order["error"]
    assert len(adapter.calls) == 1

    again = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    assert again["orders"] == []
    assert len(env["db"].orders) == 1
    assert len(adapter.calls) == 1

    reconcile_adapter = FakeAdapter(
        broker_orders=[{"order_id": "B-77", "remark": order["id"]}]
    )
    reconciled = await service.reconcile_order(
        order["id"], OWNER, adapter=reconcile_adapter, db_module=env["db"]
    )
    assert reconciled["state"] == "submitted"
    assert reconciled["futu_order_id"] == "B-77"
    assert reconcile_adapter.order_queries[0]["account_id"] == 90000001
    assert reconcile_adapter.order_queries[0]["trd_env"] == "SIMULATE"
    assert reconcile_adapter.order_queries[0]["market"] == "US"
    assert reconcile_adapter.order_queries[0]["refresh_cache"] is True
    today = service.autopilot_risk._date(datetime.now(UTC), "US")
    assert reconcile_adapter.order_queries[0]["end"] == today.isoformat()
    assert (
        reconcile_adapter.order_queries[0]["start"]
        == (today - timedelta(days=service.RECONCILE_LOOKBACK_DAYS)).isoformat()
    )


@pytest.mark.asyncio
async def test_reconcile_not_found_stays_outcome_unknown(env):
    from mcp_servers.futu_opend.adapter import FutuAdapterError

    snaps, bars = universe()
    adapter = FakeAdapter(error=FutuAdapterError("outcome_unknown", "timeout"))
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    order_id = result["orders"][0]["id"]
    reconcile_adapter = FakeAdapter(broker_orders=[])
    row = await service.reconcile_order(
        order_id, OWNER, adapter=reconcile_adapter, db_module=env["db"]
    )
    assert row["state"] == "outcome_unknown"
    assert "not found" in row["error"]
    # Reconciling again is safe and still blocks the symbol.
    again = await service.reconcile_order(
        order_id, OWNER, adapter=reconcile_adapter, db_module=env["db"]
    )
    assert again["state"] == "outcome_unknown"


@pytest.mark.asyncio
async def test_real_rejects_malformed_unlock_md5_without_leaking(env, monkeypatch):
    secret = "not-a-valid-md5-value"
    monkeypatch.setenv("FUTU_TRADE_UNLOCK_PASSWORD_MD5", secret)
    snaps, bars = universe()
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config={**CONFIG, "trd_env": "REAL"},
        adapter=adapter,
    )
    order = result["orders"][0]
    assert order["state"] == "failed"
    assert "SIMULATE" in order["error"]
    assert secret not in order["error"]
    assert adapter.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "state", "qty"),
    [
        ("FILLED_ALL", "filled", 20),
        ("CANCELLED_ALL", "cancelled", 0),
        ("CANCELLED_PART", "cancelled", 3),
        ("DELETED", "cancelled", 0),
        ("DISABLED", "cancelled", 0),
        ("FAILED", "failed", 0),
        ("TIMEOUT", "failed", 0),
        ("FILLED_PART", "submitted", 5),
    ],
)
async def test_cycle_syncs_before_checking_for_duplicates(env, status, state, qty):
    snaps, bars = universe()
    adapter = FakeAdapter()
    args = dict(
        snapshots=snaps, bars_by_code=bars, as_of=AS_OF, config=CONFIG, adapter=adapter
    )
    first = await service.sync_cycle(OWNER, **args)
    order_id = first["orders"][0]["id"]
    second = await service.sync_cycle(
        OWNER,
        **args,
        positions=[],
        broker_orders=[
            {"order_id_ex": "FUTU-1", "order_status": status, "dealt_qty": qty}
        ],
    )
    order = env["db"].orders[order_id]
    assert (order["state"], order["dealt_qty"]) == (state, qty)
    if state == "submitted":
        assert second["orders"] == []
        assert "is submitted" in second["summary"]["skipped_intents"][0]["reason"]
        assert len(adapter.calls) == 1
    else:
        assert second["orders"][0]["symbol"] == order["symbol"]
        assert len(adapter.calls) == 2


@pytest.mark.asyncio
async def test_receipts_match_once_by_remark_and_leave_unresolved_orders_alone(env):
    db = env["db"]
    order = _order_row(
        owner_id=OWNER, state="deduped", idempotency_key="key", dealt_qty=0
    )
    db.orders[order["id"]] = order
    for oid, owner, state in [
        ("other", OTHER, "submitted"),
        ("lost", OWNER, "outcome_unknown"),
    ]:
        db.orders[oid] = {
            **order,
            "owner_id": owner,
            "state": state,
            "id": oid,
            "idempotency_key": oid,
        }
    db.update_order = AsyncMock(wraps=db.update_order)
    rows = [{"remark": "key", "order_status": word} for word in (None, "", "UNKNOWN")]
    rows.append({"order_status": "FILLED_ALL"})
    assert await service.sync_broker_orders(OWNER, rows) == []
    assert (
        db.orders["lost"]["reconciled_at"] and "not found" in db.orders["lost"]["error"]
    )
    rows.extend(
        [
            {"remark": "key", "order_status": "FILLED_PART", "dealt_qty": 2},
            {
                "remark": order["id"],
                "order_status": "FILLED_ALL",
                "dealt_qty": "20",
                "dealt_avg_price": 10,
            },
            {"remark": "key", "order_status": "SUBMITTED"},
        ]
    )
    updated = await service.sync_broker_orders(OWNER, rows)
    assert [(r["id"], r["state"], r["dealt_qty"]) for r in updated] == [
        (order["id"], "filled", 20)
    ]
    assert env["paper_db"].trials != {}
    assert await service.sync_broker_orders(OWNER, rows) == []
    assert db.orders["lost"]["state"] == "outcome_unknown"
    assert db.orders[order["id"]]["paper_recorded_at"]
    assert len(env["paper_db"].positions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("positions", "held"),
    [
        ([{"code": " us.aapl ", "qty": 5}, {"code": "US.MSFT", "qty": 0}], 5),
        ([], 0),
        (None, 9),
    ],
)
async def test_exit_uses_same_holdings_as_rotation(env, monkeypatch, positions, held):
    code = "US.AAPL"
    rotate = AsyncMock(return_value={"items": [{"action": "exit", "code": code}]})
    monkeypatch.setattr(rotation_service, "run_rotation", rotate)
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[{**snapshot(code), "market": "US"}],
        bars_by_code={},
        as_of=AS_OF,
        config={
            **CONFIG,
            "symbols": [code],
            "lot_size": {"US": 1},
            "holdings": {code: 9},
        },
        positions=positions,
        adapter=adapter,
    )
    holdings = {code: held} if held else {}
    assert result["run"]["summary"]["holdings"] == holdings
    assert rotate.await_args.args[1] == list(holdings)
    if held:
        assert [(c["trd_side"], c["qty"]) for c in adapter.calls] == [("SELL", held)]
    else:
        assert adapter.calls == []
        assert "no holding" in result["summary"]["skipped_intents"][0]["reason"]


# -- paper-trial ledger writeback -------------------------------------------


def _fill_row(broker_id: str, status: str, qty: float, price: float | None = None) -> dict:
    row = {"order_id": broker_id, "order_status": status, "dealt_qty": qty}
    if price is not None:
        row["dealt_avg_price"] = price
    return row


@pytest.mark.asyncio
async def test_validate_config_accepts_optional_paper_trial_id():
    trial_id = str(uuid.uuid4())
    assert service.validate_config(CONFIG)["paper_trial_id"] is None
    cfg = service.validate_config({**CONFIG, "paper_trial_id": trial_id})
    assert cfg["paper_trial_id"] == trial_id
    with pytest.raises(service.AutopilotInvalid):
        service.validate_config({**CONFIG, "paper_trial_id": "not-a-uuid"})


@pytest.mark.asyncio
async def test_filled_buy_opens_paper_position_once(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    first = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    order_id = first["orders"][0]["id"]
    rows = [_fill_row("FUTU-1", "FILLED_ALL", 20, 9.5)]
    await service.sync_broker_orders(OWNER, rows)

    paper_db = env["paper_db"]
    assert len(paper_db.trials) == 1
    trial = next(iter(paper_db.trials.values()))
    assert (trial["name"], trial["template"]) == ("autopilot", "autopilot")
    positions = await paper_db.list_positions(OWNER, trial["id"])
    assert len(positions) == 1
    pos = positions[0]
    assert (pos["symbol"], pos["market"], pos["side"]) == ("AAA.US", "US", "long")
    assert pos["qty"] == 20.0 and pos["entry_price"] == 9.5
    assert pos["new_risk"] is None and pos["status"] == "open"
    open_fee = float(
        compute_fee(
            market="US", instrument="stock", side="buy", price=9.5, quantity=20
        ).total
    )
    assert pos["fees"] == pytest.approx(open_fee) and pos["fees"] > 0
    assert pos["fee_source"] == "estimated"
    assert env["db"].orders[order_id]["paper_recorded_at"] is not None

    # Replaying the same broker snapshot never writes a second position.
    assert await service.sync_broker_orders(OWNER, rows) == []
    assert len(await paper_db.list_positions(OWNER, trial["id"])) == 1


@pytest.mark.asyncio
async def test_filled_sell_closes_paper_position_with_net_return(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    await service.sync_broker_orders(OWNER, [_fill_row("FUTU-1", "FILLED_ALL", 20, 10.0)])
    paper_db = env["paper_db"]
    trial_id = next(iter(paper_db.trials))

    sell_id = str(uuid.uuid4())
    await env["db"].create_order(
        OWNER,
        order_id=sell_id,
        run_id=None,
        symbol="AAA.US",
        market="US",
        side="SELL",
        qty=20,
        price=12.0,
        order_type="NORMAL",
        trd_env="SIMULATE",
        account_id="90000001",
        action="exit",
        state="submitted",
        idempotency_key=sell_id,
        created_at=NOW,
    )
    await env["db"].update_order(
        OWNER, sell_id, from_states=("submitted",), values={"futu_order_id": "FUTU-SELL"}
    )
    updated = await service.sync_broker_orders(
        OWNER, [_fill_row("FUTU-SELL", "FILLED_ALL", 20, 12.0)]
    )
    assert [o["state"] for o in updated] == ["filled"]
    positions = await paper_db.list_positions(OWNER, trial_id)
    assert positions[0]["status"] == "closed"
    trades = await paper_db.list_trades(OWNER, trial_id)
    assert len(trades) == 1
    trade = trades[0]
    open_fee = float(
        compute_fee(
            market="US", instrument="stock", side="buy", price=10.0, quantity=20
        ).total
    )
    close_fee = float(
        compute_fee(
            market="US", instrument="stock", side="sell", price=12.0, quantity=20
        ).total
    )
    assert trade["exit_price"] == 12.0
    assert trade["fees"] == pytest.approx(open_fee + close_fee)
    assert trade["fees"] > 0 and trade["fee_source"] == "estimated"
    expected_net = (40.0 - open_fee - close_fee) / (10.0 * 20)
    assert trade["net_return"] == pytest.approx(expected_net)
    assert trade["net_return"] < 0.2
    assert sell_id in trade["note"]
    summary = await paper_service.summary(OWNER, trial_id)
    assert summary["closed_count"] == 1
    assert summary["total_return"] == pytest.approx(expected_net)


def _fee(market: str, side: str, price: float, qty: float) -> float:
    return float(
        compute_fee(
            market=market, instrument="stock", side=side, price=price, quantity=qty
        ).total
    )


def _submitted_order(
    order_id: str,
    *,
    symbol: str,
    market: str,
    side: str,
    qty: float,
    price: float,
    futu_order_id: str,
) -> dict:
    return _order_row(
        id=order_id,
        owner_id=OWNER,
        symbol=symbol,
        market=market,
        side=side,
        qty=qty,
        price=price,
        state="submitted",
        futu_order_id=futu_order_id,
        idempotency_key=order_id,
        dealt_qty=0,
        action="enter" if side == "BUY" else "exit",
        paper_recorded_at=None,
        paper_skipped_at=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("symbol", "market", "qty", "buy_price", "sell_price"),
    [("AAA.US", "US", 20.0, 10.0, 12.0), ("HK.00700", "HK", 100.0, 10.0, 12.0)],
)
async def test_paper_writeback_fees_match_compute_fee_and_net_return(
    env, symbol, market, qty, buy_price, sell_price
):
    db = env["db"]
    buy_id, sell_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.orders[buy_id] = _submitted_order(
        buy_id,
        symbol=symbol,
        market=market,
        side="BUY",
        qty=qty,
        price=buy_price,
        futu_order_id="FUTU-B",
    )
    await service.sync_broker_orders(
        OWNER, [_fill_row("FUTU-B", "FILLED_ALL", qty, buy_price)]
    )
    paper_db = env["paper_db"]
    trial_id = next(iter(paper_db.trials))
    pos = (await paper_db.list_positions(OWNER, trial_id))[0]
    open_fee = _fee(market, "buy", buy_price, qty)
    assert open_fee > 0
    assert pos["fees"] == pytest.approx(open_fee)
    assert pos["fee_source"] == "estimated"

    db.orders[sell_id] = _submitted_order(
        sell_id,
        symbol=symbol,
        market=market,
        side="SELL",
        qty=qty,
        price=sell_price,
        futu_order_id="FUTU-S",
    )
    await service.sync_broker_orders(
        OWNER, [_fill_row("FUTU-S", "FILLED_ALL", qty, sell_price)]
    )
    trade = (await paper_db.list_trades(OWNER, trial_id))[0]
    close_fee = _fee(market, "sell", sell_price, qty)
    assert trade["fees"] == pytest.approx(open_fee + close_fee)
    assert trade["fee_source"] == "estimated"
    gross = (sell_price - buy_price) * qty
    expected = (gross - open_fee - close_fee) / (buy_price * qty)
    assert trade["net_return"] == pytest.approx(expected)
    assert trade["net_return"] < (sell_price - buy_price) / buy_price


@pytest.mark.asyncio
async def test_paper_writeback_prefers_actual_broker_fee(env):
    db = env["db"]
    buy_id = str(uuid.uuid4())
    db.orders[buy_id] = _submitted_order(
        buy_id,
        symbol="AAA.US",
        market="US",
        side="BUY",
        qty=20.0,
        price=10.0,
        futu_order_id="FUTU-B",
    )
    row = _fill_row("FUTU-B", "FILLED_ALL", 20.0, 10.0)
    row["total_fee"] = 1.25
    await service.sync_broker_orders(OWNER, [row])
    trial_id = next(iter(env["paper_db"].trials))
    pos = (await env["paper_db"].list_positions(OWNER, trial_id))[0]
    assert pos["fees"] == pytest.approx(1.25)
    assert pos["fee_source"] == "actual"


def test_instrument_of_detects_option_codes():
    assert service._instrument_of("US.AAPL250117C00200000") == "option"
    assert service._instrument_of("HK.TCH250130P400000") == "option"
    assert service._instrument_of("HK.00700") == "stock"
    assert service._instrument_of("US.AAPL") == "stock"
    assert service._instrument_of("US.BRK.B") == "stock"


@pytest.mark.asyncio
async def test_option_fill_uses_option_fee_schedule(env):
    db = env["db"]
    buy_id = str(uuid.uuid4())
    symbol = "US.AAPL250117C00200000"
    db.orders[buy_id] = _submitted_order(
        buy_id,
        symbol=symbol,
        market="US",
        side="BUY",
        qty=1.0,
        price=2.5,
        futu_order_id="FUTU-OPT",
    )
    await service.sync_broker_orders(OWNER, [_fill_row("FUTU-OPT", "FILLED_ALL", 1.0, 2.5)])
    trial_id = next(iter(env["paper_db"].trials))
    pos = (await env["paper_db"].list_positions(OWNER, trial_id))[0]
    expected = float(
        compute_fee(
            market="US", instrument="option", side="buy", price=2.5, quantity=1
        ).total
    )
    stock_fee = _fee("US", "buy", 2.5, 1.0)
    assert pos["fees"] == pytest.approx(expected) and expected > 0
    assert pos["fees"] != pytest.approx(stock_fee)
    assert pos["fee_source"] == "estimated"


@pytest.mark.asyncio
async def test_fill_in_unsupported_market_is_skipped_once_with_note(env):
    db = env["db"]
    buy_id = str(uuid.uuid4())
    db.orders[buy_id] = _submitted_order(
        buy_id,
        symbol="JP.7203",
        market="JP",
        side="BUY",
        qty=100.0,
        price=2500.0,
        futu_order_id="FUTU-JP",
    )
    rows = [_fill_row("FUTU-JP", "FILLED_ALL", 100.0, 2500.0)]
    updated = await service.sync_broker_orders(OWNER, rows)
    assert [o["state"] for o in updated] == ["filled"]
    stored = db.orders[buy_id]
    assert stored["paper_recorded_at"] is None
    assert stored["paper_skipped_at"] is not None
    assert "paper_skipped: no fee source" in stored["error"]
    assert env["paper_db"].trials == {}
    assert await service.sync_broker_orders(OWNER, rows) == []


@pytest.mark.asyncio
async def test_filled_buy_records_new_risk_from_stop_pct_config(env):
    snaps, bars = universe()
    cfg = {**CONFIG, "risk": {"stop_pct": 0.05}}
    await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=cfg,
        adapter=FakeAdapter(),
    )
    await service.sync_broker_orders(
        OWNER,
        [_fill_row("FUTU-1", "FILLED_ALL", 20, 9.5)],
        configs=[cfg],
    )
    trial_id = next(iter(env["paper_db"].trials))
    pos = (await env["paper_db"].list_positions(OWNER, trial_id))[0]
    assert pos["stop_price"] == pytest.approx(9.5 * 0.95)
    # equity fraction: notional 190 * 5% / total_capital 1000 = 0.0095
    assert pos["new_risk"] == pytest.approx(0.0095)
    candidate = paper_service.build_candidate([pos], [])
    assert candidate["open_positions"][0]["new_risk"] == pytest.approx(0.0095)


@pytest.mark.asyncio
async def test_partial_fill_is_written_once_per_delta(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    await service.sync_broker_orders(OWNER, [_fill_row("FUTU-1", "FILLED_PART", 5, 10.0)])
    assert [p["qty"] for p in env["paper_db"].positions.values()] == [5]
    await service.sync_broker_orders(
        OWNER, [_fill_row("FUTU-1", "FILLED_PART", 1, 9.0)]
    )
    await service.sync_broker_orders(
        OWNER, [_fill_row("FUTU-1", "FILLED_ALL", 20, 11.5)]
    )
    trial = next(iter(env["paper_db"].trials.values()))
    positions = await env["paper_db"].list_positions(OWNER, trial["id"])
    assert sorted((p["qty"], p["entry_price"]) for p in positions) == [
        (5, 10),
        (15, 12),
    ]


@pytest.mark.asyncio
async def test_configured_paper_trial_id_receives_fill(env):
    paper_db = env["paper_db"]
    configured = await paper_service.create_trial(
        OWNER,
        {"name": "mine", "template": "manual", "symbols": ["AAA.US"], "account_id": "90000001"},
        db_module=paper_db,
    )
    snaps, bars = universe()
    adapter = FakeAdapter()
    await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config={**CONFIG, "paper_trial_id": configured["id"]}, adapter=adapter,
    )
    await service.sync_broker_orders(
        OWNER,
        [_fill_row("FUTU-1", "FILLED_ALL", 20, 10.0)],
        paper_trial_id=configured["id"],
    )
    assert list(paper_db.trials) == [configured["id"]]
    positions = await paper_db.list_positions(OWNER, configured["id"])
    assert len(positions) == 1 and positions[0]["symbol"] == "AAA.US"


# -- multi-config, global reconcile, rate-limit retry, legacy close ----------


@pytest.mark.asyncio
async def test_load_configs_returns_every_active_config(monkeypatch):
    hk = {
        **CONFIG,
        "account_id": "90000002",
        "symbols": ["HK.00700"],
        "lot_size": {"HK": 100},
    }

    async def active(owner_id, **kwargs):
        return [
            {"structured": {}},
            {"structured": CONFIG},
            {"version": {"structured": hk}},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    configs, errors = await service.load_configs(OWNER)
    assert [c["account_id"] for c in configs] == ["90000001", "90000002"]
    assert errors == []
    assert (await service.load_config(OWNER))["account_id"] == "90000001"


@pytest.mark.asyncio
async def test_load_configs_skips_invalid_config_and_keeps_valid_ones(monkeypatch):
    bad = {**CONFIG, "account_id": "not-an-int"}

    async def active(owner_id, **kwargs):
        return [
            {"asset_id": "bad-asset", "structured": bad},
            {"asset_id": "good-asset", "structured": CONFIG},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    configs, errors = await service.load_configs(OWNER)
    assert [c["account_id"] for c in configs] == ["90000001"]
    assert len(errors) == 1
    assert "bad-asset" in errors[0] and "account_id" in errors[0]
    assert (await service.load_config(OWNER))["account_id"] == "90000001"


@pytest.mark.asyncio
async def test_validate_config_wraps_nested_rotation_and_allocation_errors():
    bad_rotation = {**CONFIG, "rotation_config": {"universe": {}}}
    with pytest.raises(service.AutopilotInvalid) as err:
        service.validate_config(bad_rotation)
    assert "rotation_config" in str(err.value)

    bad_allocation = {**CONFIG, "allocation_config": {"reserve_pct": 9}}
    with pytest.raises(service.AutopilotInvalid) as err:
        service.validate_config(bad_allocation)
    assert "allocation_config" in str(err.value)


@pytest.mark.asyncio
async def test_load_configs_skips_bad_nested_configs_and_keeps_good(monkeypatch):
    bad_rotation = {**CONFIG, "rotation_config": {"universe": {}}}
    bad_allocation = {**CONFIG, "allocation_config": {"reserve_pct": 9}}

    async def active(owner_id, **kwargs):
        return [
            {"asset_id": "bad-rotation", "structured": bad_rotation},
            {"asset_id": "bad-allocation", "structured": bad_allocation},
            {"asset_id": "good", "structured": CONFIG},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    configs, errors = await service.load_configs(OWNER)
    assert [c["account_id"] for c in configs] == ["90000001"]
    assert len(errors) == 2
    assert any("bad-rotation" in e and "rotation_config" in e for e in errors)
    assert any("bad-allocation" in e and "allocation_config" in e for e in errors)
    assert (await service.load_config(OWNER))["rotation_config"]["selection"][
        "max_positions"
    ] == 1


@pytest.mark.asyncio
async def test_api_config_skips_bad_nested_rotation_config(api_app, monkeypatch):
    bad_rotation = {**CONFIG, "rotation_config": {"universe": {}}}

    async def active(owner_id, **kwargs):
        return [
            {"asset_id": "bad-rotation", "structured": bad_rotation},
            {"asset_id": "good", "structured": CONFIG},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/autopilot/config")
    assert response.status_code == 200
    assert response.json()["account_id"] == "****0001"


@pytest.mark.asyncio
async def test_load_configs_all_invalid_reports_reasons(monkeypatch):
    bad = {**CONFIG, "account_id": "not-an-int"}

    async def active(owner_id, **kwargs):
        return [{"asset_id": "bad-asset", "structured": bad}]

    monkeypatch.setattr(private_assets, "active_policies", active)
    with pytest.raises(service.AutopilotConfigMissing) as err:
        await service.load_configs(OWNER)
    assert "bad-asset" in str(err.value)
    assert "account_id" in str(err.value)


@pytest.mark.asyncio
async def test_api_config_skips_invalid_first_config(api_app, monkeypatch):
    bad = {**CONFIG, "account_id": "not-an-int"}

    async def active(owner_id, **kwargs):
        return [
            {"asset_id": "bad-asset", "structured": bad},
            {"asset_id": "good-asset", "structured": CONFIG},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/autopilot/config")
    assert response.status_code == 200
    body = response.json()
    assert body["account_id"] == "****0001"


@pytest.mark.asyncio
async def test_reconcile_open_orders_groups_by_account_env_market_and_records_errors(
    env,
):
    db = env["db"]
    a = _order_row(
        id="ord-a",
        owner_id=OWNER,
        symbol="AAA.US",
        market="US",
        state="submitted",
        account_id="90000001",
        futu_order_id="FUTU-A",
        idempotency_key="ord-a",
        dealt_qty=0,
    )
    b = _order_row(
        id="ord-b",
        owner_id=OWNER,
        symbol="HK.00700",
        market="HK",
        side="SELL",
        state="deduped",
        account_id="90000002",
        futu_order_id="FUTU-B",
        idempotency_key="ord-b",
        dealt_qty=0,
    )
    c = _order_row(
        id="ord-c",
        owner_id=OWNER,
        symbol="BBB.US",
        market="US",
        state="outcome_unknown",
        account_id="90000001",
        idempotency_key="ord-c",
        dealt_qty=0,
    )
    for row in (a, b, c):
        db.orders[row["id"]] = row
    adapter = FakeAdapter()
    adapter.history_errors[("90000002", "HK")] = OSError("OpenD offline")
    adapter.history_rows = {
        ("90000001", "US"): [_fill_row("FUTU-A", "FILLED_ALL", 20, 10.0)],
    }
    updated = await service.reconcile_open_orders(
        OWNER, adapter=adapter, as_of=date(2026, 1, 10), db_module=db
    )
    assert [(r["id"], r["state"]) for r in updated] == [("ord-a", "filled")]
    assert adapter.calls == []
    assert sorted(
        (c["account_id"], c["trd_env"], c["market"]) for c in adapter.history_calls
    ) == [(90000001, "SIMULATE", "US"), (90000002, "SIMULATE", "HK")]
    assert all(
        (c["start"], c["end"]) == ("2026-01-03", "2026-01-10")
        for c in adapter.history_calls
    )
    assert db.orders["ord-a"]["state"] == "filled"
    assert db.orders["ord-b"]["state"] == "deduped"
    assert (
        "OpenD offline" in db.orders["ord-b"]["error"]
        and db.orders["ord-b"]["reconciled_at"]
    )
    assert db.orders["ord-c"]["state"] == "outcome_unknown"
    assert db.orders["ord-a"]["paper_recorded_at"] is not None


@pytest.mark.asyncio
async def test_submit_retries_on_order_rate_limit_then_succeeds(env, monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    rate = RuntimeError("查询未完成订单频率太高，请求失败，每30秒最多10次")
    adapter = FakeAdapter()
    adapter.place_errors = [rate, rate]
    snaps, bars = universe()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    order = result["orders"][0]
    assert order["state"] == "submitted"
    assert len(adapter.calls) == 3
    assert sleeps == [15.0, 30.0]


@pytest.mark.asyncio
async def test_outcome_unknown_is_not_retried_as_rate_limit(env, monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)

    class UnknownError(Exception):
        code = "outcome_unknown"

    adapter = FakeAdapter()
    adapter.place_errors = [UnknownError("frequency-like text on unknown write")]
    snaps, bars = universe()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    order = result["orders"][0]
    assert order["state"] == "outcome_unknown"
    assert len(adapter.calls) == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_second_account_can_use_same_symbol(env):
    snaps, bars = universe()
    adapter = FakeAdapter()
    first = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    second = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config={**CONFIG, "account_id": "90000002"}, adapter=adapter,
    )
    assert first["orders"][0]["state"] == "submitted"
    assert second["orders"][0]["state"] == "submitted"
    assert len(adapter.calls) == 2


@pytest.mark.asyncio
async def test_submit_marks_failed_after_rate_limit_retries_exhausted(env, monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    rate = RuntimeError("查询未完成订单频率太高，请求失败，每30秒最多10次")
    adapter = FakeAdapter()
    adapter.place_errors = [rate, rate, rate]
    snaps, bars = universe()
    result = await service.sync_cycle(
        OWNER, snapshots=snaps, bars_by_code=bars, as_of=AS_OF,
        config=CONFIG, adapter=adapter,
    )
    order = result["orders"][0]
    assert order["state"] == "failed"
    assert "频率太高" in order["error"]
    assert len(adapter.calls) == 3
    assert sleeps == [15.0, 30.0]


@pytest.mark.asyncio
async def test_filled_legacy_sell_without_paper_position_is_skipped_once(env):
    db = env["db"]
    sell_id = "33333333-3333-3333-3333-333333333333"
    row = _order_row(
        id=sell_id,
        owner_id=OWNER,
        symbol="US.TSLA",
        market="US",
        side="SELL",
        action="exit",
        state="submitted",
        futu_order_id="FUTU-LEGACY",
        idempotency_key=sell_id,
        dealt_qty=0,
    )
    row["paper_skipped_at"] = None
    row["paper_recorded_at"] = None
    db.orders[sell_id] = row
    broker_rows = [_fill_row("FUTU-LEGACY", "FILLED_ALL", 5, 200.0)]
    updated = await service.sync_broker_orders(OWNER, broker_rows)
    assert [o["state"] for o in updated] == ["filled"]
    stored = db.orders[sell_id]
    assert stored["paper_recorded_at"] is None
    assert stored["paper_skipped_at"] is not None
    assert "legacy_close" in stored["error"]
    assert env["paper_db"].trials == {}
    assert env["paper_db"].trades == {}
    assert await service.sync_broker_orders(OWNER, broker_rows) == []
    assert db.orders[sell_id]["state"] == "filled"


@pytest.mark.asyncio
async def test_dry_run_approval_never_blocks(env):
    env["policies"].append(policy_asset("require_approval"))
    snaps, bars = universe()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=CONFIG,
        adapter=FakeAdapter(),
        place=False,
    )
    order = result["orders"][0]
    assert order["state"] == "dry_run"
    assert order["policy_verdict"]["verdict"] == "require_approval"


@pytest.mark.asyncio
async def test_unknown_partial_cancel_uses_actual_fee_and_broker_time(env):
    db = env["db"]
    order = _order_row(owner_id=OWNER, state="outcome_unknown", dealt_qty=0)
    db.orders[order["id"]] = order
    adapter = FakeAdapter(
        broker_orders=[
            dict(
                _fill_row("B", "FILLED_PART", 3, 10),
                remark=order["id"],
                updated_time="2026-12-30 11:00:00",
            )
        ]
    )
    adapter.history_rows = [
        dict(
            _fill_row("B", "CANCELLED_PART", 1, 9),
            remark=order["id"],
            updated_time="2026-12-30 11:01:00",
        )
    ]
    adapter.order_fees = Mock(return_value=[{"order_id": "B", "fee_amount": 0.75}])
    await service.reconcile_open_orders(OWNER, adapter=adapter)
    assert (order["state"], order["futu_order_id"], order["dealt_qty"]) == (
        "cancelled",
        "B",
        3,
    )
    (pos,) = env["paper_db"].positions.values()
    assert (pos["qty"], pos["entry_price"], pos["fees"], pos["fee_source"]) == (
        3,
        10,
        0.75,
        "actual",
    )
    comparison = order["policy_verdict"]["fee_comparison"]
    assert comparison["estimated_fee"] + comparison[
        "actual_minus_estimate"
    ] == pytest.approx(0.75)
    adapter.order_fees.assert_called_once_with(90000001, "SIMULATE", "US", ["B"])
    assert pos["entry_time"] == datetime(2026, 12, 30, 16, tzinfo=UTC)
    assert not adapter.calls

    order["actual_fee"] = None
    order["paper_recorded_fees"] = 1.25
    order["state"] = "submitted"
    adapter.history_rows = []
    adapter.broker_orders[0].update(fee_amount=0.75, updated_time="2026-12-30 11:02:00")
    await service.reconcile_open_orders(OWNER, adapter=adapter)
    assert order["policy_verdict"]["fee_comparison"] == {
        "estimated_fee": 1.25, "actual_fee": 0.75, "actual_minus_estimate": -0.5,
    }


@pytest.mark.asyncio
async def test_reprice_waits_for_terminal_and_caps_by_sellable_and_remaining(
    env, monkeypatch
):
    monkeypatch.setattr(
        rotation_service,
        "run_rotation",
        AsyncMock(return_value={"items": [{"code": "HK.03988", "action": "exit"}]}),
    )
    cfg = {**CONFIG, "symbols": ["HK.03988"], "lot_size": {"HK": 1}}
    old = _order_row(
        owner_id=OWNER,
        symbol="HK.03988",
        market="HK",
        side="SELL",
        action="exit",
        state="submitted",
        qty=100,
        price=6.16,
        futu_order_id="B",
        dealt_qty=0,
    )
    env["db"].orders[old["id"]] = old
    api = FakeAdapter()
    api.cancel_order = Mock()
    args = dict(
        snapshots=[{"code": "HK.03988", "market": "HK", "bid_price": 6.155}],
        bars_by_code={},
        config=cfg,
        adapter=api,
        as_of=AS_OF,
        positions=[{"code": "HK.03988", "qty": 100, "can_sell_qty": 90}],
    )
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 12, 30, 11, tzinfo=UTC))
    await service.sync_cycle(OWNER, **args)
    api.cancel_order.assert_not_called()
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 12, 31, 2, tzinfo=UTC))
    await service.sync_cycle(OWNER, **args)
    assert old["state"] == "cancelling" and not api.calls
    await service.sync_cycle(
        OWNER, **args, broker_orders=[_fill_row("B", "FILLED_PART", 30, 6.16)]
    )
    assert old["state"] == "cancelling" and not api.calls
    await service.sync_cycle(
        OWNER, **args, broker_orders=[_fill_row("B", "CANCELLED_PART", 40, 6.16)]
    )
    assert [(c["qty"], c["price"]) for c in api.calls] == [(60, 6.155)]
    api.cancel_order.assert_called_once()


@pytest.mark.asyncio
async def test_reconcile_is_scoped_and_loads_trial_risk_once(env, monkeypatch):
    cfg = {**CONFIG, "risk": {"stop_pct": 0.05}}
    trial = await paper_service.create_trial(
        OWNER,
        {
            "name": "mine",
            "template": "manual",
            "account_id": cfg["account_id"],
            "symbols": ["AAA.US"],
        },
    )
    cfg["paper_trial_id"] = trial["id"]
    loader = AsyncMock(return_value=([cfg], []))
    monkeypatch.setattr(service, "load_configs", loader)
    rows = env["db"].orders
    for account in ("90000001", "90000002"):
        rows[account] = _order_row(
            id=account,
            owner_id=OWNER,
            account_id=account,
            state="submitted",
            futu_order_id="same",
            dealt_qty=0,
        )
    api = FakeAdapter()
    api.history_rows = {("90000001", "US"): [_fill_row("same", "FILLED_ALL", 20, 10)]}
    api.history_errors[("90000002", "US")] = OSError("unavailable")
    summary = []
    await service.reconcile_open_orders(OWNER, adapter=api, summary=summary)
    loader.assert_awaited_once()
    assert rows["90000001"]["paper_trial_id"] == trial["id"]
    (pos,) = env["paper_db"].positions.values()
    assert pos["new_risk"] == pytest.approx(0.01) and pos["stop_price"] == 9.5
    assert (
        rows["90000002"]["state"] == "submitted"
        and "unavailable" in rows["90000002"]["error"]
    )
    assert any(
        r["checked_at"] and r["error"] and "unavailable" in r["error"] for r in summary
    )


@pytest.mark.asyncio
async def test_option_budget_rounding_and_risk_use_broker_multiplier(env, monkeypatch):
    code = "US.AAPL270108C300000"
    cfg = {
        **CONFIG,
        "symbols": [code],
        "lot_size": {"US": 1},
        "risk": {"stop_pct": 0.04},
    }
    monkeypatch.setattr(
        rotation_service,
        "run_rotation",
        AsyncMock(return_value={"items": [{"code": code, "action": "enter"}]}),
    )
    api = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[
            {"code": code, "last_price": 2.004, "option_contract_multiplier": 50}
        ],
        bars_by_code={},
        as_of=AS_OF,
        config=cfg,
        adapter=api,
        risk_config={"stop_loss_pct": 0.1},
    )
    (order,) = result["orders"]
    assert (order["qty"], order["price"]) == (2, 2)
    await service.sync_broker_orders(OWNER, [_fill_row("FUTU-1", "FILLED_ALL", 2, 2)])
    (pos,) = env["paper_db"].positions.values()
    assert (pos["multiplier"], pos["stop_price"], pos["new_risk"]) == (50, 1.8, 0.02)


@pytest.mark.asyncio
async def test_no_unverified_or_ambiguous_cross_account_fill(env):
    snaps, bars = universe()
    api = FakeAdapter()
    api.list_accounts = lambda: [{"acc_id": 90000001, "trd_env": "REAL"}]
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=CONFIG,
        adapter=api,
    )
    assert result["orders"][0]["state"] == "failed" and not api.calls
    db = env["db"]
    for account in ("90000001", "90000002"):
        db.orders[account] = _order_row(
            id=account,
            owner_id=OWNER,
            account_id=account,
            state="submitted",
            futu_order_id="same",
            dealt_qty=0,
        )
    assert not await service.sync_broker_orders(
        OWNER, [_fill_row("same", "FILLED_ALL", 20, 10)]
    )
    assert not env["paper_db"].positions


@pytest.mark.asyncio
async def test_cancel_fill_all_cannot_reprice_from_stale_holdings(env, monkeypatch):
    code = "US.AAPL"
    monkeypatch.setattr(
        rotation_service,
        "run_rotation",
        AsyncMock(return_value={"items": [{"code": code, "action": "exit"}]}),
    )
    old = _order_row(
        owner_id=OWNER,
        symbol=code,
        side="SELL",
        action="exit",
        state="cancelling",
        reprice_pending=True,
        qty=20,
        futu_order_id="B",
        dealt_qty=0,
    )
    env["db"].orders[old["id"]] = old
    api = FakeAdapter()
    api.cancel_order = Mock()
    await service.sync_cycle(
        OWNER,
        snapshots=[{"code": code, "last_price": 10}],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        adapter=api,
        positions=[{"code": code, "qty": 20, "can_sell_qty": 20}],
        broker_orders=[_fill_row("B", "FILLED_ALL", 20, 10)],
    )
    assert old["state"] == "filled" and not api.calls


@pytest.mark.asyncio
async def test_missing_fill_price_is_requeried_without_inventing_limit(env):
    row = _order_row(
        owner_id=OWNER, state="submitted", dealt_qty=0, futu_order_id="B", price=50
    )
    env["db"].orders[row["id"]] = row
    await service.sync_broker_orders(OWNER, [_fill_row("B", "FILLED_ALL", 20)])
    assert not env["paper_db"].positions and row["state"] == "filled"
    api = FakeAdapter(broker_orders=[_fill_row("B", "FILLED_ALL", 20, 48)])
    await service.reconcile_open_orders(OWNER, adapter=api)
    (pos,) = env["paper_db"].positions.values()
    assert pos["entry_price"] == 48 and row["paper_recorded_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "market,code,currency,close",
    [("US", "US.AAA", "USD", "21:00"), ("HK", "HK.00700", "HKD", "08:00")],
)
async def test_na_currency_uses_only_matching_single_market_account(
    env, market, code, currency, close
):
    ledger = env["db"].ledger
    ledger.latest_snapshot.return_value.update(
        currency=None, raw={"currency": "N/A", "frozen_cash": 100}
    )
    ledger.list_accounts.return_value = [
        {"acc_id": 90000002, "trd_env": "SIMULATE", "markets": ["CN"]},
        {"acc_id": 90000001, "trd_env": "REAL", "markets": ["CN"]},
        {"acc_id": 90000001, "trd_env": "SIMULATE", "markets": [market]},
    ]
    cfg = {
        **CONFIG,
        "symbols": [code],
        "lot_size": {market: 10},
        "rotation_config": {
            **ROTATION_CONFIG,
            "universe": {**ROTATION_CONFIG["universe"], "markets": [market]},
        },
    }
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[{**snapshot(code), "as_of": f"2026-01-09T{close}:00Z"}],
        bars_by_code={code: make_bars([10, 11, 12, 13, 14])},
        as_of=AS_OF,
        config=cfg,
        adapter=adapter,
    )
    ledger.list_accounts.assert_awaited_once_with(OWNER)
    plan = result["summary"]["allocation"]
    assert (plan["currency"], plan["available_cash"]) == (currency, 700)
    assert [(o["side"], o["qty"]) for o in result["orders"]] == [("BUY", 20)]
    assert len(adapter.calls) == 1


def test_cn_account_requires_consistent_symbols_and_positions():
    accounts = [{"acc_id": 90000001, "trd_env": "SIMULATE", "markets": ["CN"]}]
    cfg = {**CONFIG, "symbols": ["CN.600000"]}
    held = [{"code": "000001.CN", "qty": 100, "currency": "CNY"}]
    assert service._single_market_currency(accounts, cfg, held) == "CNY"


def _two_slots():
    return {
        **CONFIG,
        "rotation_config": {
            **ROTATION_CONFIG,
            "selection": {**ROTATION_CONFIG["selection"], "max_positions": 2},
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "markets,extra,position",
    [
        ([], [], None),
        (["US", "HK"], [], None),
        (["US"], ["HK.00700"], None),
        (["US"], [], {"code": "CCC.US", "currency": "HKD"}),
        (["US"], [], {"code": "HK.00700"}),
    ],
)
async def test_na_currency_rejects_ambiguous_market_or_position(
    env, markets, extra, position
):
    ledger = env["db"].ledger
    ledger.latest_snapshot.return_value.update(currency=None)
    ledger.list_accounts.return_value = [
        {"acc_id": 90000001, "trd_env": "SIMULATE", "markets": markets}
    ]
    snaps, bars = universe()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config={**_two_slots(), "symbols": CONFIG["symbols"] + extra},
        positions=[{**position, "qty": 1, "market_val": 10}] if position else [],
        adapter=FakeAdapter(),
    )
    assert result["summary"]["allocation"] is None
    assert any(s["action"] == "enter" for s in result["summary"]["skipped_intents"])
    assert not any(o["side"] == "BUY" for o in result["orders"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "amounts,error",
    [
        (None, "no active allocation config"),
        ({"retired": 10}, "unknown strategy"),
        ({"trend": 0}, "strategy_amounts"),
    ],
)
async def test_allocation_error_preserves_rotation_and_stop_loss_sells(
    env, amounts, error
):
    snaps, bars = universe()
    cfg = _two_slots()
    if amounts is None:
        cfg.pop("allocation_config")
    else:
        env["db"].orders["old"] = _order_row(
            owner_id=OWNER, symbol="OLD.US", risk_basis={"strategy_amounts": amounts}
        )
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=cfg,
        positions=[
            {"code": "CCC.US", "qty": 10, "cost_price": 10},
            {"code": "BBB.US", "qty": 10, "cost_price": 20},
        ],
        risk_config={"stop_loss_pct": 0.1},
        adapter=adapter,
    )
    assert error in result["summary"]["allocation_error"]
    assert result["summary"]["risk"]["exits"][0]["symbol"] == "BBB.US"
    assert {(o["symbol"], o["side"]) for o in result["orders"]} == {
        ("CCC.US", "SELL"),
        ("BBB.US", "SELL"),
    }
    assert len(adapter.calls) == 2


@pytest.mark.asyncio
async def test_currency_scoped_cash_freeze_and_strategy_headroom(env, monkeypatch):
    db = env["db"]
    snaps, bars = universe()
    decision = datetime.fromisoformat("2026-01-09T16:30:00-05:00")
    db.ledger.latest_snapshot.return_value.update(cash=610, raw={"frozen_cash": 100})
    db.ledger.list_snapshot_positions.return_value = [
        {
            "code": "CCC.US",
            "qty": 39,
            "market_val": 390,
            "strategy": "trend",
            "currency": "USD",
        },
        {"code": "HK.00700", "qty": 0, "market_val": 9900, "currency": "HKD"},
        {"code": "BBB.US", "qty": 20, "market_val": 200, "acc_id": 9999},
    ]
    for key, extra in {
        "partial": {
            "qty": 10,
            "dealt_qty": 5,
            "multiplier": 2,
            "state": "submitted",
            "submitted_at": datetime(2026, 1, 9, 20, tzinfo=UTC),
        },
        "local": {"qty": 5},
        "elsewhere": {"account_id": "90000002"},
        "other_currency": {"market": "HK"},
        "other_env": {"trd_env": "REAL"},
        "sale": {"side": "SELL"},
    }.items():
        db.orders[key] = _order_row(
            owner_id=OWNER,
            id=key,
            symbol="OTHER.US",
            risk_basis={"strategy_amounts": {"value": 100}},
            **extra,
        )
    cfg = {
        **CONFIG,
        "lot_size": {"US": 1},
        "rotation_config": {
            **ROTATION_CONFIG,
            "selection": {
                **ROTATION_CONFIG["selection"],
                "max_positions": 3,
                "enter_rank": 2,
                "exit_rank": 3,
            },
        },
        "allocation_config": {
            **ALLOCATION_CONFIG,
            "strategies": [
                {"name": name, "enabled": True, "weight": 1, "max_weight": 1}
                for name in ("trend", "value")
            ],
        },
    }
    evaluate = AsyncMock(wraps=policy_evaluator.evaluate)
    monkeypatch.setattr(policy_evaluator, "evaluate", evaluate)
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=decision,
        config=cfg,
        adapter=FakeAdapter(),
    )
    db.ledger.latest_snapshot.assert_awaited_once_with(OWNER, 90000001, "SIMULATE")
    db.ledger.list_snapshot_positions.assert_awaited_once_with(OWNER, 1)
    assert (
        result["rotation_run"]["config"]["decision_time"] == "2026-01-09T21:30:00+00:00"
    )
    plan = result["summary"]["allocation"]
    assert (plan["currency"], plan["cash"], plan["frozen"], plan["available_cash"]) == (
        "USD",
        610,
        150,
        260,
    )
    trend, value = plan["strategies"]
    assert (trend["invested"], trend["available_amount"]) == (390, 10)
    assert (value["pending"], value["available_amount"]) == (150, 250)
    assert [o["qty"] for o in result["orders"]] == [25, 1]
    assert [
        call.kwargs["context"]["cash"] for call in evaluate.await_args_list
    ] == pytest.approx([460, 210])
    assert all(call.kwargs["as_of"] == decision for call in evaluate.await_args_list)
    assert sum(
        o["risk_basis"]["strategy_amounts"]["trend"] for o in result["orders"]
    ) == pytest.approx(10)


@pytest.mark.asyncio
async def test_future_balance_never_becomes_buying_power_and_missing_quotes_keep_slot(
    env,
):
    snaps, bars = universe()
    db = env["db"]
    db.ledger.latest_snapshot.return_value["observed_at"] = datetime(
        2026, 1, 10, 1, tzinfo=UTC
    )
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config=CONFIG,
        adapter=FakeAdapter(),
    )
    assert not result["orders"]
    assert "ledger cash" in result["summary"]["skipped_intents"][0]["reason"]
    result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code=bars,
        as_of=AS_OF,
        config={**CONFIG, "holdings": {"GONE.US": 10}},
        adapter=FakeAdapter(),
    )
    assert not result["orders"]
    assert (
        next(
            row["action"]
            for row in result["rotation_run"]["items"]
            if row["code"] == "GONE.US"
        )
        == "hold"
    )


@pytest.mark.parametrize("lot, expected", [(2.0, 2), (1.5, 10), (True, 10), (0, 10)])
def test_security_lot_precedes_market(lot, expected):
    intents, skipped = service._intents(
        cfg=CONFIG,
        rotation_items=[dict(code="US.A", action="enter")],
        snapshots_by_code={"US.A": dict(snapshot("US.A"), lot_size=lot)},
    )
    assert not skipped and intents[0]["lot"] == expected


@pytest.mark.asyncio
async def test_screen_merges_holdings_and_falls_back():
    cfg = service.validate_config(dict(CONFIG, universe={"US": {}}))
    api = Mock()
    api.stock_filter.return_value = [{"code": "US.NEW"}]
    assert await service.cycle_symbols(cfg, api, ["US.HELD"]) == (
        ["US.NEW", "US.HELD"],
        {},
    )
    api.stock_filter.side_effect = RuntimeError("offline")
    assert await service.cycle_symbols(cfg, api, []) == (
        cfg["symbols"],
        {"US": "offline"},
    )

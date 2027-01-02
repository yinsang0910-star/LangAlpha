"""Paper trial ledger: owner isolation, open/close accounting, summary, L4 wiring."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from market_protocol.calendars import get_calendar

from src.packs.finance.validation.gates import evaluate_layers
from src.server.app.paper_trials import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import paper_trials as service
from src.server.services import strategy_trials as trials_service

pytestmark = pytest.mark.pack("finance")

OWNER = "owner-a"
OTHER = "owner-b"
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
T0 = datetime(2026, 1, 2, tzinfo=UTC)
LOOSE_CONFIG = {
    "L1": {
        "min_risk_groups": 1,
        "bootstrap_resamples": 100,
        "max_drawdown_limit": 1.0,
    },
    "L2": {"n_train_blocks": 1, "pbo_max": 0.5, "dsr_min": 0.0},
    "L4": {
        "min_closed_trades": 1,
        "rolling_oos_window": 1,
        "require_oos_positive": True,
    },
}


class FakePaperDb:
    """In-memory stand-in for ``src.server.database.paper_trials``."""

    def __init__(self) -> None:
        self.trials: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.trades: dict[str, dict] = {}
        self.strategy_trial_owners: dict[str, str] = {}

    def _owned(self, owner_id: str, trial_id: str) -> dict | None:
        row = self.trials.get(trial_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return row

    async def strategy_link(self, strategy_trial_id: str) -> dict | None:
        if owner := self.strategy_trial_owners.get(strategy_trial_id):
            return dict(owner_id=owner, strategy_version=None)
        return None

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

    async def set_state(
        self, owner_id: str, trial_id: str, state: str, *, at, ended_at
    ) -> dict | None:
        row = self._owned(owner_id, trial_id)
        if row is None:
            return None
        row.update(state=state, ended_at=ended_at, updated_at=at)
        return dict(row)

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
        self,
        owner_id: str,
        trial_id: str,
        position_id: str,
        *,
        exit_price,
        exit_time,
        fees,
        net_return,
        holding_days,
        note,
        fee_source=None,
        qty,
        expected_qty,
        multiplier,
        conn=None,
        at,
    ) -> dict | None:
        position = self.positions.get(position_id)
        if position is None or position["paper_trial_id"] != trial_id:
            return None
        if self._owned(owner_id, trial_id) is None or position["status"] != "open":
            return None
        if qty < expected_qty:
            position["qty"] -= float(qty)
            position["fees"] *= float(1 - qty / expected_qty)
        else:
            position.update(
                status="closed",
                exit_price=exit_price,
                exit_time=exit_time,
                net_return=net_return,
                updated_at=at,
            )
        trade = {
            "id": str(uuid.uuid4()),
            "paper_trial_id": trial_id,
            "symbol": position["symbol"],
            "market": position["market"],
            "side": position["side"],
            "qty": float(qty),
            "multiplier": multiplier,
            "entry_price": position["entry_price"],
            "exit_price": exit_price,
            "entry_time": position["entry_time"],
            "exit_time": exit_time,
            "fees": fees,
            "net_return": net_return,
            "holding_days": holding_days,
            "note": note,
            "fee_source": fee_source,
        }
        self.trades[trade["id"]] = trade
        return {"position": dict(position), "trade": dict(trade)}

    async def latest_for_strategy_trial(
        self, owner_id: str, strategy_trial_id: str
    ) -> dict | None:
        rows = [
            r
            for r in self.trials.values()
            if r["owner_id"] == owner_id
            and r.get("strategy_trial_id") == strategy_trial_id
        ]
        if not rows:
            return None
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return dict(rows[0])


def trial_in(**overrides) -> dict:
    data = {
        "name": "paper trend",
        "template": "trend",
        "params": {"ma_window": 20},
        "symbols": ["TEST.HK"],
        "account_id": "sim-1",
    }
    data.update(overrides)
    return data


def open_in(**overrides) -> dict:
    data = {
        "symbol": "TEST.HK",
        "market": "HK",
        "side": "long",
        "qty": 10,
        "entry_price": 100.0,
        "entry_time": T0,
        "stop_price": 98.0,
        "fees": 5.0,
        "fee_source": "estimated",
    }
    data.update(overrides)
    return data


@pytest.fixture
def db() -> FakePaperDb:
    return FakePaperDb()


@pytest.mark.asyncio
async def test_create_get_list_state_and_owner_isolation(db):
    own_strategy = str(uuid.uuid4())
    other_strategy = str(uuid.uuid4())
    db.strategy_trial_owners.update({own_strategy: OWNER, other_strategy: OTHER})

    with pytest.raises(service.PaperTrialForbidden):
        await service.create_trial(
            OWNER, trial_in(strategy_trial_id=other_strategy), db_module=db
        )
    with pytest.raises(service.PaperTrialInvalid):
        await service.create_trial(
            OWNER, trial_in(strategy_trial_id=str(uuid.uuid4())), db_module=db
        )
    created = await service.create_trial(
        OWNER, trial_in(strategy_trial_id=own_strategy), db_module=db
    )
    assert created["state"] == "running"
    assert created["strategy_trial_id"] == own_strategy
    assert created["account_id"] == "sim-1"

    listed = await service.list_trials(OWNER, db_module=db)
    assert [t["id"] for t in listed] == [created["id"]]
    assert await service.list_trials(OTHER, db_module=db) == []
    with pytest.raises(service.PaperTrialInvalid):
        await service.list_trials(OWNER, state="bogus", db_module=db)

    detail = await service.get_trial(OWNER, created["id"], db_module=db)
    assert detail["positions"] == [] and detail["trades"] == []
    assert detail["summary"]["closed_count"] == 0
    assert detail["summary"]["open_count"] == 0

    with pytest.raises(service.PaperTrialForbidden):
        await service.get_trial(OTHER, created["id"], db_module=db)
    with pytest.raises(service.PaperTrialNotFound):
        await service.get_trial(OWNER, str(uuid.uuid4()), db_module=db)
    with pytest.raises(service.PaperTrialNotFound):
        await service.get_trial(OWNER, "not-a-uuid", db_module=db)

    stopped = await service.set_state(OWNER, created["id"], "stopped", db_module=db)
    assert stopped["state"] == "stopped" and stopped["ended_at"] is None
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_open(
            OWNER, created["id"], open_in(), db_module=db
        )
    completed = await service.set_state(
        OWNER, created["id"], "completed", db_module=db
    )
    assert completed["state"] == "completed" and completed["ended_at"] is not None
    ended_at = completed["ended_at"]
    # completed is terminal; it cannot be reopened or moved to stopped/running.
    for state in ("running", "stopped"):
        with pytest.raises(service.PaperTrialInvalid):
            await service.set_state(OWNER, created["id"], state, db_module=db)
    same = await service.set_state(OWNER, created["id"], "completed", db_module=db)
    assert same["state"] == "completed" and same["ended_at"] == ended_at
    with pytest.raises(service.PaperTrialInvalid):
        await service.set_state(OWNER, created["id"], "bogus", db_module=db)

    for bad in (
        trial_in(name=""),
        trial_in(template=""),
        trial_in(symbols=[]),
        trial_in(params=[]),
        trial_in(account_id=""),
        trial_in(strategy_trial_id="not-a-uuid"),
    ):
        with pytest.raises(service.PaperTrialInvalid):
            await service.create_trial(OWNER, bad, db_module=db)


@pytest.mark.asyncio
async def test_fee_source_recorded_and_mixed_round_trip(db):
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    tid = trial["id"]
    pos = await service.record_open(
        OWNER,
        tid,
        open_in(fees=10.0, fee_source="estimated"),
        db_module=db,
    )
    assert pos["fees"] == pytest.approx(10.0)
    assert pos["fee_source"] == "estimated"
    trade = await service.record_close(
        OWNER,
        tid,
        pos["id"],
        {
            "exit_price": 110.0,
            "exit_time": T0 + timedelta(days=2),
            "fees": 5.0,
            "fee_source": "actual",
        },
        db_module=db,
    )
    assert trade["fees"] == pytest.approx(15.0)
    assert trade["fee_source"] == "mixed"
    assert trade["net_return"] == pytest.approx((100.0 - 15.0) / 1000.0)
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_open(
            OWNER, tid, open_in(fee_source="guessed"), db_module=db
        )
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_open(
            OWNER, tid, open_in(fees=5.0, fee_source=None), db_module=db
        )
    pos2 = await service.record_open(
        OWNER, tid, open_in(fees=0.0, fee_source="actual"), db_module=db
    )
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_close(
            OWNER,
            tid,
            pos2["id"],
            {"exit_price": 110.0, "fees": 5.0},
            db_module=db,
        )


@pytest.mark.asyncio
async def test_open_close_summary_and_validation(db):
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    tid = trial["id"]

    long_open = await service.record_open(OWNER, tid, open_in(), db_module=db)
    assert long_open["status"] == "open"
    assert long_open["new_risk"] == pytest.approx(0.02)

    long_trade = await service.record_close(
        OWNER,
        tid,
        long_open["id"],
        {
            "exit_price": 110.0,
            "exit_time": T0 + timedelta(days=2),
            "fees": 5.0,
            "fee_source": "estimated",
            "note": "target",
        },
        db_module=db,
    )
    # gross 10*10=100, fees 5+5=10, net 90 on notional 1000.
    assert long_trade["net_return"] == pytest.approx(0.09)
    assert long_trade["fees"] == pytest.approx(10.0)
    assert long_trade["holding_days"] == pytest.approx(2.0)
    assert long_trade["note"] == "target"

    short_open = await service.record_open(
        OWNER,
        tid,
        open_in(side="short", entry_price=50.0, qty=20, fees=0.0, stop_price=None),
        db_module=db,
    )
    assert short_open["new_risk"] is None
    short_trade = await service.record_close(
        OWNER,
        tid,
        short_open["id"],
        {"exit_price": 45.0, "exit_time": T0 + timedelta(days=3)},
        db_module=db,
    )
    assert short_trade["net_return"] == pytest.approx(0.10)

    losing = await service.record_open(
        OWNER,
        tid,
        open_in(
            symbol="LOSS.HK",
            entry_price=10.0,
            qty=100,
            fees=0.0,
            stop_price=None,
            new_risk=0.004,
        ),
        db_module=db,
    )
    assert losing["new_risk"] == pytest.approx(0.004)
    await service.record_close(
        OWNER,
        tid,
        losing["id"],
        {"exit_price": 9.0, "exit_time": T0 + timedelta(days=4)},
        db_module=db,
    )

    still_open = await service.record_open(
        OWNER,
        tid,
        open_in(
            symbol="OPEN.HK",
            entry_price=20.0,
            qty=5,
            fees=0.0,
            stop_price=19.6,
            entry_time=T0 + timedelta(days=5),
        ),
        db_module=db,
    )
    assert still_open["new_risk"] == pytest.approx(0.02)

    detail = await service.get_trial(OWNER, tid, db_module=db)
    summary = detail["summary"]
    assert summary["closed_count"] == 3
    assert summary["open_count"] == 1
    assert summary["win_rate"] == pytest.approx(2 / 3)
    assert summary["mean_net_return"] == pytest.approx(0.03)
    assert summary["total_return"] == pytest.approx(1.09 * 1.10 * 0.90 - 1.0)
    assert summary["max_drawdown"] == pytest.approx(0.10)
    assert summary["expectancy"] == pytest.approx(30.0)
    # Closed position no longer open; trade persists.
    closed_pos = next(p for p in detail["positions"] if p["id"] == long_open["id"])
    assert closed_pos["status"] == "closed"
    assert closed_pos["net_return"] == pytest.approx(0.09)
    # Position keeps its opening fee; the trade carries round-trip fees.
    assert closed_pos["fees"] == pytest.approx(5.0)
    assert long_trade["fees"] == pytest.approx(10.0)
    assert len(detail["trades"]) == 3
    assert (await service.summary(OWNER, tid, db_module=db)) == summary

    with pytest.raises(service.PaperTrialInvalid):
        await service.record_close(
            OWNER, tid, long_open["id"], {"exit_price": 111.0}, db_module=db
        )
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_close(
            OWNER,
            tid,
            still_open["id"],
            {"exit_price": 21.0, "exit_time": T0 - timedelta(days=1)},
            db_module=db,
        )
    with pytest.raises(service.PaperTrialNotFound):
        await service.record_close(
            OWNER, tid, str(uuid.uuid4()), {"exit_price": 21.0}, db_module=db
        )
    with pytest.raises(service.PaperTrialForbidden):
        await service.record_close(
            OTHER, tid, still_open["id"], {"exit_price": 21.0}, db_module=db
        )

    for bad_open in (
        open_in(symbol=""),
        open_in(market=""),
        open_in(side="sideways"),
        open_in(qty=0),
        open_in(entry_price=-1),
        open_in(stop_price=0),
        open_in(fees=-1),
        open_in(new_risk=-0.1),
        open_in(entry_time="not-a-time"),
    ):
        with pytest.raises(service.PaperTrialInvalid):
            await service.record_open(OWNER, tid, bad_open, db_module=db)
    with pytest.raises(service.PaperTrialInvalid):
        await service.record_close(
            OWNER, tid, still_open["id"], {"exit_price": 0}, db_module=db
        )


def _closes() -> list[float]:
    price, closes = 100.0, []
    for i in range(160):
        price *= 0.94 if (i and i % 15 == 0) else 1.012
        closes.append(price)
    return closes


def _sessions(count: int = 160) -> list[date]:
    calendar = get_calendar("XHKG")
    day, out = date(2026, 1, 2), []
    while len(out) < count:
        if calendar.is_trading_day(day):
            out.append(day)
        day += timedelta(days=1)
    return out


def make_bars() -> list[dict]:
    bars = []
    for close, day in zip(_closes(), _sessions(), strict=True):
        prev = bars[-1]["close"] if bars else close
        bars.append(
            {
                "time_key": day.isoformat(),
                "open": prev,
                "high": max(prev, close) * 1.001,
                "low": min(prev, close) * 0.999,
                "close": close,
                "volume": 1_000_000.0,
                "ktype": "K_DAY",
                "autype": "QFQ",
            }
        )
    return bars


def flat_bars() -> list[dict]:
    return [
        {
            "time_key": day.isoformat(),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1_000_000.0,
            "ktype": "K_DAY",
            "autype": "QFQ",
        }
        for day in _sessions()
    ]


def bars_provider(symbol, start, end):
    if symbol.upper() == "BENCH.HK":
        return flat_bars()
    return make_bars()


class FakeStrategyDb:
    """Minimal in-memory stand-in for ``database/strategy_trials``."""

    def __init__(self) -> None:
        self.families: dict[tuple[str, str], str] = {}
        self.trials: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}

    async def get_or_create_family(self, owner_id: str, family_key: str) -> str:
        return self.families.setdefault((owner_id, family_key), str(uuid.uuid4()))

    async def create_trial(self, owner_id: str, **fields) -> dict:
        row = {
            "id": str(uuid.uuid4()),
            "owner_id": owner_id,
            "state": "draft",
            "created_at": NOW,
            "updated_at": NOW,
            **fields,
        }
        self.trials[row["id"]] = row
        return dict(row)

    async def get_trial(self, owner_id: str, trial_id: str, conn=None) -> dict | None:
        row = self.trials.get(trial_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return dict(row)

    async def trial_owner(self, trial_id: str) -> str | None:
        row = self.trials.get(trial_id)
        return row["owner_id"] if row else None

    async def list_trials(self, owner_id, *, state=None, limit=100):
        rows = [
            dict(r)
            for r in self.trials.values()
            if r["owner_id"] == owner_id and (state is None or r["state"] == state)
        ]
        return rows[:limit]

    async def set_trial_state(self, owner_id, trial_id, state, *, at) -> None:
        row = self.trials.get(trial_id)
        if row and row["owner_id"] == owner_id:
            row["state"] = state
            row["updated_at"] = at

    async def list_runs(self, owner_id, trial_id):
        return [
            dict(r)
            for r in self.runs.values()
            if r["owner_id"] == owner_id and r["trial_id"] == trial_id
        ]

    async def start_run(self, owner_id: str, trial_id: str) -> dict:
        run_no = max(
            (r["run_no"] for r in self.runs.values() if r["trial_id"] == trial_id),
            default=0,
        ) + 1
        row = {
            "id": str(uuid.uuid4()),
            "trial_id": trial_id,
            "owner_id": owner_id,
            "run_no": run_no,
            "status": "running",
            "metrics": {},
            "layers": {},
            "verdict": {},
            "error": None,
            "created_at": NOW,
            "finished_at": None,
        }
        self.runs[row["id"]] = row
        return dict(row)

    async def finish_run(self, owner_id, run_id, **fields) -> dict:
        row = self.runs[run_id]
        row.update(fields)
        return dict(row)

    async def list_family_series(self, family_id: str, *, as_of=None) -> list[dict]:
        out = []
        for row in sorted(self.runs.values(), key=lambda r: r["run_no"]):
            trial = self.trials[row["trial_id"]]
            if trial["family_id"] != family_id or row["status"] != "completed":
                continue
            metrics = row["metrics"]
            if (
                as_of is None
                or datetime.fromisoformat(metrics["decision_time"]) <= as_of
            ):
                out.append(
                    {"version": metrics["version"], "daily": metrics["daily_returns"]}
                )
        return out


@pytest.mark.asyncio
async def test_gates_l4_real_default_thresholds_pass_and_fail(db):
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    tid = trial["id"]
    for i in range(30):
        opened = await service.record_open(
            OWNER,
            tid,
            open_in(
                symbol=f"WIN{i}.HK",
                qty=1,
                entry_price=100.0,
                fees=0.0,
                stop_price=None,
                entry_time=T0 + timedelta(days=i),
            ),
            db_module=db,
        )
        await service.record_close(
            OWNER,
            tid,
            opened["id"],
            {
                "exit_price": 101.0,
                "exit_time": T0 + timedelta(days=i, hours=1),
            },
            db_module=db,
        )
    await service.record_open(
        OWNER,
        tid,
        open_in(
            symbol="OPEN.HK",
            qty=1,
            entry_price=100.0,
            fees=0.0,
            stop_price=99.6,
            entry_time=T0 + timedelta(days=31),
        ),
        db_module=db,
    )
    detail = await service.get_trial(OWNER, tid, db_module=db)
    candidate = {
        "paper": service.build_candidate(detail["positions"], detail["trades"])
    }
    assert candidate["paper"]["closed_trades"] == pytest.approx([0.01] * 30)
    assert candidate["paper"]["oos_returns"] == pytest.approx([0.01] * 30)
    assert candidate["paper"]["open_positions"][0]["new_risk"] == pytest.approx(0.004)

    assert evaluate_layers(candidate)["L4"]["measurement_only"]
    config = {
        "L4": {
            "min_closed_trades": 30,
            "max_new_risk_per_position": 0.005,
            "rolling_oos_window": 10,
            "require_oos_positive": True,
        }
    }
    result = evaluate_layers(candidate, config)
    l4 = result["L4"]
    assert l4["passed"] is True, l4
    assert l4["gaps"] == {}
    assert l4["metrics"]["closed_trades"] == 30
    assert l4["metrics"]["open_positions"] == 1
    assert l4["metrics"]["total_new_risk"] == pytest.approx(0.004)
    assert l4["metrics"]["worst_rolling_oos_mean"] == pytest.approx(0.01)

    # One short of the configured 30 fails the gate (not "insufficient").
    short = evaluate_layers(
        {"paper": service.build_candidate([], detail["trades"][:29])}, config
    )["L4"]
    assert short["passed"] is False
    assert "min_closed_trades" in short["gaps"]
    assert "paper_missing" not in short["gaps"]

    # Missing both new_risk and stop_price is unknown risk, not zero: fails L4
    # even with 30 profitable closed trades and all other limits satisfied.
    unknown = service.build_candidate(
        [
            {
                "status": "open",
                "symbol": "UNKNOWN.HK",
                "market": "HK",
                "entry_price": 100.0,
                "stop_price": None,
                "new_risk": None,
            }
        ],
        detail["trades"],
    )
    assert unknown["open_positions"][0]["new_risk"] is None
    unknown_l4 = evaluate_layers({"paper": unknown}, config)["L4"]
    assert unknown_l4["passed"] is False
    assert "new_risk_missing:0" in unknown_l4["gaps"]
    assert unknown_l4["metrics"]["missing_new_risk"] == 1

    # Risk above DEFAULT max_new_risk_per_position (0.005) fails.
    risky = evaluate_layers(
        {
            "paper": service.build_candidate(
                [
                    {
                        "status": "open",
                        "symbol": "OPEN.HK",
                        "market": "HK",
                        "entry_price": 100.0,
                        "stop_price": 99.0,
                        "new_risk": None,
                    }
                ],
                detail["trades"],
            )
        },
        config,
    )["L4"]
    assert risky["passed"] is False
    assert "new_risk_per_position:0" in risky["gaps"]

    # No paper trial at all stays insufficient.
    missing = evaluate_layers({}, config)["L4"]
    assert missing["passed"] is False and "paper_missing" in missing["gaps"]


@pytest.mark.asyncio
async def test_run_trial_reads_linked_paper_trial_for_l4(monkeypatch, db):
    monkeypatch.setattr(service, "_db", lambda: db)
    strategy_db = FakeStrategyDb()
    strategy_trial = await trials_service.create_trial(
        OWNER,
        {
            "name": "linked trial",
            "template": "trend",
            "params": {
                "ma_window": 20,
                "lookback": 20,
                "min_return": 0.03,
                "band": None,
                "arm_gain": 0.15,
                "give_back": 0.05,
                "stale_days": 10,
                "stale_max_return": 0.02,
                "target_weight": 1.0,
                "lot_size": 1,
                "min_holding_bars": 1,
            },
            "symbols": ["TEST.HK"],
            "start_date": date(2026, 1, 2),
            "end_date": date(2026, 6, 30),
            "initial_capital": 100_000.0,
            "slippage_bps": 0.0,
            "impact_bps": 0.0,
            "benchmark": "BENCH.HK",
        },
        db_module=strategy_db,
    )
    first = await trials_service.run_trial(
        OWNER,
        strategy_trial["id"],
        bars_provider=bars_provider,
        config=LOOSE_CONFIG,
        db_module=strategy_db,
    )
    assert first["status"] == "completed", first
    version = first["metrics"]["version"]

    async def strategy_link(trial_id):
        assert trial_id == strategy_trial["id"]
        return dict(owner_id=OWNER, strategy_version=version)

    monkeypatch.setattr(db, "strategy_link", strategy_link)
    paper = await service.create_trial(
        OWNER,
        trial_in(strategy_trial_id=strategy_trial["id"]),
        db_module=db,
    )
    linked_at = paper["started_at"]
    assert paper["params"]["linked_at"] == linked_at.isoformat()
    assert paper["params"]["strategy_version"] == version
    old = await service.record_open(OWNER, paper["id"], open_in(), db_module=db)
    await service.record_close(
        OWNER,
        paper["id"],
        old["id"],
        {"exit_price": 90, "exit_time": linked_at - timedelta(seconds=1)},
        db_module=db,
    )
    opened = await service.record_open(
        OWNER,
        paper["id"],
        open_in(
            symbol="CLOSED.HK", qty=1, entry_price=100.0, fees=0.0, stop_price=None
        ),
        db_module=db,
    )
    await service.record_close(
        OWNER,
        paper["id"],
        opened["id"],
        {
            "exit_price": 101.0,
            "exit_time": linked_at,
        },
        db_module=db,
    )
    await service.record_open(
        OWNER,
        paper["id"],
        open_in(symbol="OPEN.HK", qty=1, entry_price=100.0, fees=0.0, stop_price=99.6),
        db_module=db,
    )

    run = await trials_service.run_trial(
        OWNER,
        strategy_trial["id"],
        bars_provider=bars_provider,
        config=LOOSE_CONFIG,
        db_module=strategy_db,
    )
    assert run["status"] == "completed", run
    l4 = run["layers"]["L4"]
    assert l4["status"] == "pass", l4
    assert l4["passed"] is True
    assert l4["metrics"]["closed_trades"] == 1
    assert l4["metrics"]["open_positions"] == 1
    assert "L4" not in run["verdict"]["insufficient_layers"]

    mismatch = await service.linked_candidate(
        OWNER, strategy_trial["id"], version="other", db_module=db
    )
    assert mismatch["closed_trades"] == mismatch["oos_returns"] == []

    # An identical rerun cannot supply independent evidence for L2.
    second = await trials_service.run_trial(
        OWNER,
        strategy_trial["id"],
        bars_provider=bars_provider,
        config=LOOSE_CONFIG,
        db_module=strategy_db,
    )
    assert second["layers"]["L2"]["metrics"]["n_trials"] == 1
    assert second["layers"]["L2"]["status"] == "insufficient"
    assert second["verdict"]["passed"] is False
    assert strategy_db.trials[strategy_trial["id"]]["state"] != "validated"


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app(monkeypatch, db):
    monkeypatch.setattr(service, "_db", lambda: db)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


@pytest.mark.asyncio
async def test_api_routes_owner_scope_and_session(api_app, db):
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/paper-trials",
            json={
                "name": "paper",
                "template": "trend",
                "symbols": ["TEST.HK"],
                "account_id": "sim-1",
            },
        )
        assert created.status_code == 200, created.text
        trial = created.json()
        assert trial["state"] == "running"
        assert trial["summary"]["closed_count"] == 0
        tid = trial["id"]

        opened = await client.post(
            f"/api/v1/paper-trials/{tid}/open",
            json={
                "symbol": "TEST.HK",
                "market": "HK",
                "qty": 10,
                "entry_price": 100,
                "entry_time": T0.isoformat(),
                "stop_price": 98,
                "fees": 0,
                "fee_source": "paper",
            },
        )
        assert opened.status_code == 200, opened.text
        position = opened.json()
        assert position["new_risk"] == pytest.approx(0.02)

        closed = await client.post(
            f"/api/v1/paper-trials/{tid}/close",
            json={
                "position_id": position["id"],
                "exit_price": 110,
                "exit_time": (T0 + timedelta(days=2)).isoformat(),
                "fees": 0,
            },
        )
        assert closed.status_code == 200, closed.text
        assert closed.json()["net_return"] == pytest.approx(0.10)

        detail = await client.get(f"/api/v1/paper-trials/{tid}")
        assert detail.status_code == 200
        assert detail.json()["summary"]["closed_count"] == 1
        assert detail.json()["summary"]["win_rate"] == pytest.approx(1.0)
        assert len(detail.json()["trades"]) == 1

        listed = await client.get("/api/v1/paper-trials")
        assert listed.status_code == 200
        assert len(listed.json()["trials"]) == 1

        stopped = await client.post(
            f"/api/v1/paper-trials/{tid}/state", json={"state": "stopped"}
        )
        assert stopped.status_code == 200
        assert stopped.json()["state"] == "stopped"

        refused = await client.post(
            f"/api/v1/paper-trials/{tid}/open",
            json={"symbol": "X", "market": "HK", "qty": 1, "entry_price": 1},
        )
        assert refused.status_code == 422

        bad_state = await client.post(
            f"/api/v1/paper-trials/{tid}/state", json={"state": "bogus"}
        )
        assert bad_state.status_code == 422

    # Another owner's session gets 403; missing gets 404.
    api_app.dependency_overrides[get_principal] = lambda: _principal(OTHER)
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (await client.get(f"/api/v1/paper-trials/{tid}")).status_code == 403
        assert (
            await client.get(f"/api/v1/paper-trials/{uuid.uuid4()}")
        ).status_code == 404

    # Non-session tokens may read but not write.
    api_app.dependency_overrides[get_principal] = lambda: _principal(OWNER, "computer")
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/paper-trials")).status_code == 200
        refused = await client.post(
            "/api/v1/paper-trials",
            json={"name": "x", "template": "trend", "symbols": ["TEST.HK"]},
        )
        assert refused.status_code == 403


@pytest.mark.asyncio
async def test_partial_option_close_allocates_fees_and_keeps_remainder(db):
    tid = (await service.create_trial(OWNER, trial_in(), db_module=db))["id"]
    pos = await service.record_open(
        OWNER,
        tid,
        open_in(
            symbol="US.TLN270108C445000", market="US", qty=3, entry_price=2, fees=3
        ),
        db_module=db,
    )
    trade = await service.record_close(
        OWNER,
        tid,
        pos["id"],
        {"qty": 1, "exit_price": 3, "fees": 1, "fee_source": "actual"},
        db_module=db,
    )
    assert (trade["qty"], trade["fees"], trade["net_return"]) == (1, 2, 0.49)
    remaining = await db.get_position(OWNER, tid, pos["id"])
    assert (remaining["qty"], remaining["status"], remaining["fees"]) == (2, "open", 2)


@pytest.mark.asyncio
async def test_missing_and_unsourced_zero_fee_are_invalid(db):
    tid = (await service.create_trial(OWNER, trial_in(), db_module=db))["id"]
    for data in (
        open_in(fees=0, fee_source=None),
        {k: v for k, v in open_in().items() if k != "fees"},
    ):
        with pytest.raises(service.PaperTrialInvalid):
            await service.record_open(OWNER, tid, data, db_module=db)


@pytest.mark.asyncio
async def test_close_review(db, monkeypatch):
    from unittest.mock import AsyncMock
    from src.server.services import strategy_trials

    proposal = AsyncMock()
    monkeypatch.setattr(strategy_trials, "propose_once", proposal)
    trial = await service.create_trial(
        OWNER, trial_in(params={"min_closed_trades": 1}), db_module=db
    )
    pos = await service.record_open(
        OWNER, trial["id"], open_in(fees=2, fee_source="actual"), db_module=db
    )
    await service.record_close(
        OWNER,
        trial["id"],
        pos["id"],
        dict(
            exit_price=110,
            exit_time=T0 + timedelta(days=2),
            fees=3,
            fee_source="actual",
        ),
        db_module=db,
    )
    assert (
        next(iter(proposal.await_args.kwargs["structured"]["markets"].values()))[
            "total_fees"
        ]
        == 5
    )


@pytest.mark.asyncio
async def test_legacy_closes_do_not_count_for_review_or_l4(monkeypatch, db):
    from unittest.mock import AsyncMock
    from src.server.services import strategy_trials

    proposal = AsyncMock()
    monkeypatch.setattr(strategy_trials, "propose_once", proposal)
    trial = await service.create_trial(
        OWNER, trial_in(params={"min_closed_trades": 2}), db_module=db
    )
    rows = [
        dict(
            id=str(i),
            note=note,
            market="HK",
            symbol="HK.00700",
            net_return=0.01,
            fees=1,
            entry_price=50,
            qty=2,
        )
        for i, note in enumerate(
            ["[legacy_backfilled] import", "legacy_close: old", "new"]
        )
    ]
    monkeypatch.setattr(db, "list_trades", AsyncMock(return_value=rows))
    await service.review_due(OWNER, trial, db)
    proposal.assert_not_awaited()
    assert service.build_candidate([], rows)["closed_trades"] == [0.01]
    rows.append(dict(rows[-1], id="3"))
    await service.review_due(OWNER, trial, db)
    assert proposal.await_args.args[1] == dict(paper_trial=trial["id"], closed_count=2)
    assert proposal.await_args.kwargs["evidence"] == [
        {"paper_trade": "2"},
        {"paper_trade": "3"},
    ]


def test_paper_summary_separates_amounts():
    rows = [
        dict(currency=c, market=m, entry_price=100, qty=2, net_return=r)
        for c, m, r in [("USD", "US", 0.1), ("HKD", "HK", -0.1)]
    ]
    summary = service.compute_summary(rows)
    assert summary["return_basis"] == "sequential_compounded"
    assert summary["total_return"] == pytest.approx(-0.01)
    assert summary["expectancy"] is None
    assert {g["currency"]: g["expectancy"] for g in summary["groups"]} == {
        "USD": 20,
        "HKD": -20,
    }


@pytest.mark.asyncio
async def test_state_change_locks_trial_before_checking_open_quantity(monkeypatch):
    from unittest.mock import MagicMock
    from src.server.database import paper_trials as store

    pool = MagicMock()
    conn = pool.return_value.__aenter__.return_value
    conn.transaction = MagicMock()
    conn.cursor = MagicMock()
    cur = conn.cursor.return_value.__aenter__.return_value
    cur.fetchone.side_effect = [{"state": "running"}, {"exists": 1}]
    monkeypatch.setattr(store, "get_db_connection", pool)
    with pytest.raises(ValueError, match="close open positions first"):
        await store.set_state(OWNER, "t", "completed", at=NOW, ended_at=NOW)
    lock, check = cur.execute.await_args_list
    assert "FOR UPDATE" in lock.args[0]
    assert "status='open'" in check.args[0] and "qty > 0" in check.args[0]

"""Strategy trial ledger: create/run persistence, family key, gates, isolation.

The database module is replaced by an in-memory fake with the same function
contract as ``database/strategy_trials.py``; bars come from a synthetic
provider so no OpenD or network is touched.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from market_protocol.calendars import get_calendar

from src.server.app.strategy_trials import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import strategy_trials as service

pytestmark = pytest.mark.pack("finance")

OWNER = "owner-a"
OTHER = "owner-b"
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
LOOSE_CONFIG = {
    "L1": {
        "min_risk_groups": 1,
        "bootstrap_resamples": 100,
        "max_drawdown_limit": 1.0,
    },
    "L2": {"n_train_blocks": 1, "pbo_max": 0.5, "dsr_min": 0.0},
    "L3": {"max_depth_participation": 1},
    "L4": {
        "min_closed_trades": 1,
        "rolling_oos_window": 1,
        "require_oos_positive": False,
    },
}
PAPER = {
    "open_positions": [{"symbol": "TEST.HK", "market": "HK", "new_risk": 0.004}],
    "closed_trades": [0.01],
    "oos_returns": [0.01],
}
TREND_PARAMS = {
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
}


class FakeDb:
    """In-memory stand-in for ``src.server.database.strategy_trials``."""

    def __init__(self) -> None:
        self.families: dict[tuple[str, str], str] = {}
        self.trials: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}

    def _trial(self, owner_id: str, trial_id: str) -> dict | None:
        return self.trials.get(trial_id)

    async def get_or_create_family(self, owner_id: str, family_key: str) -> str:
        key = (owner_id, family_key)
        if key not in self.families:
            self.families[key] = str(uuid.uuid4())
        return self.families[key]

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

    async def get_trial(self, owner_id: str, trial_id: str) -> dict | None:
        row = self.trials.get(trial_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return dict(row)

    async def trial_owner(self, trial_id: str) -> str | None:
        row = self.trials.get(trial_id)
        return row["owner_id"] if row else None

    async def list_trials(self, owner_id: str, *, state=None, limit=100) -> list[dict]:
        rows = [
            dict(r)
            for r in self.trials.values()
            if r["owner_id"] == owner_id and (state is None or r["state"] == state)
        ]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows[:limit]

    async def set_trial_state(self, owner_id, trial_id, state, *, at) -> None:
        row = self.trials.get(trial_id)
        if row and row["owner_id"] == owner_id:
            row["state"] = state
            row["updated_at"] = at

    async def list_runs(self, owner_id: str, trial_id: str) -> list[dict]:
        rows = [
            dict(r)
            for r in self.runs.values()
            if r["owner_id"] == owner_id and r["trial_id"] == trial_id
        ]
        rows.sort(key=lambda r: r["run_no"], reverse=True)
        return rows

    async def start_run(self, owner_id: str, trial_id: str) -> dict:
        existing = [
            r["run_no"] for r in self.runs.values() if r["trial_id"] == trial_id
        ]
        row = {
            "id": str(uuid.uuid4()),
            "trial_id": trial_id,
            "owner_id": owner_id,
            "run_no": max(existing, default=0) + 1,
            "status": "running",
            "metrics": {},
            "layers": {},
            "verdict": {},
            "error": None,
            "created_at": NOW,
            "finished_at": None,
        }
        self.trials[trial_id]["state"] = "backtesting"
        self.runs[row["id"]] = row
        return dict(row)

    async def finish_run(self, owner_id, run_id, **fields) -> dict:
        row = self.runs[run_id]
        assert row["owner_id"] == owner_id
        row.update(fields)
        if row["verdict"].get("passed"):
            self.trials[row["trial_id"]]["state"] = "validated"
        return dict(row)

    async def list_family_series(self, family_id: str, *, as_of):
        out = []
        for row in sorted(
            self.runs.values(), key=lambda r: (r["created_at"], r["run_no"])
        ):
            trial = self.trials[row["trial_id"]]
            if trial["family_id"] != family_id or row["status"] != "completed":
                continue
            metrics = row["metrics"]
            if datetime.fromisoformat(metrics["decision_time"]) <= as_of:
                out.append(
                    {"version": metrics["version"], "daily": metrics["daily_returns"]}
                )
        return out


def _closes() -> list[float]:
    """Steady 1.2% uptrend with periodic 6% dip: several profitable trades."""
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


def make_bars(symbol: str = "TEST.HK") -> list[dict]:
    bars = []
    for close, day in zip(_closes(), _sessions(), strict=True):
        prev = bars[-1]["close"] if bars else close
        bars.append(
            {
                "time_key": day.isoformat(),
                "open_depth": 1_000_000,
                "close_depth": 1_000_000,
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
    upper = symbol.upper()
    if upper == "BENCH.HK":
        return flat_bars()
    if upper == "MISSING.HK":
        return []
    return make_bars(symbol)


def trial_in(**overrides) -> dict:
    data = {
        "name": "trend trial",
        "template": "trend",
        "params": dict(TREND_PARAMS),
        "symbols": ["TEST.HK"],
        "start_date": date(2026, 1, 2),
        "end_date": date(2026, 6, 30),
        "initial_capital": 100_000.0,
        "slippage_bps": 0.0,
        "impact_bps": 0.0,
    }
    data.update(overrides)
    return data


@pytest.fixture(autouse=True)
def no_policies(monkeypatch):
    original = service.propose_once
    monkeypatch.setattr("src.server.services.strategy_trials.propose_once", AsyncMock())
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[]),
    )
    # No linked paper trial unless a test wires one.
    monkeypatch.setattr(
        "src.server.services.paper_trials.linked_candidate",
        AsyncMock(return_value=None),
    )
    return original


@pytest.mark.asyncio
async def test_create_get_list_and_family_grouping():
    db = FakeDb()
    a = await service.create_trial(OWNER, trial_in(), db_module=db)
    b = await service.create_trial(
        OWNER,
        trial_in(name="same family", params={**TREND_PARAMS, "min_return": 0.05}),
        db_module=db,
    )
    c = await service.create_trial(
        OWNER,
        trial_in(start_date=date(2026, 1, 2), end_date=date(2026, 7, 31)),
        db_module=db,
    )
    assert a["state"] == "draft"
    assert a["family_id"] == b["family_id"]
    assert c["family_id"] != a["family_id"]
    # The whole family is listable, including trials in different states.
    db.trials[b["id"]]["state"] = "rejected"
    family_trials = [t for t in db.trials.values() if t["family_id"] == a["family_id"]]
    assert {t["id"] for t in family_trials} == {a["id"], b["id"]}

    listed = await service.list_trials(OWNER, db_module=db)
    assert {t["id"] for t in listed} == {a["id"], b["id"], c["id"]}
    assert await service.list_trials(OTHER, db_module=db) == []
    assert [
        t["id"]
        for t in await service.list_trials(OWNER, state="rejected", db_module=db)
    ] == [b["id"]]

    detail = await service.get_trial(OWNER, a["id"], db_module=db)
    assert detail["runs"] == []


@pytest.mark.asyncio
async def test_create_validates_input():
    db = FakeDb()
    for bad in (
        trial_in(template="nope"),
        trial_in(params={"unknown": 1}),
        trial_in(params={k: v for k, v in TREND_PARAMS.items() if k != "band"}),
        trial_in(params={}),
        trial_in(symbols=[]),
        trial_in(start_date=date(2026, 6, 1), end_date=date(2026, 1, 1)),
        trial_in(initial_capital=0),
        trial_in(slippage_bps=-1),
        trial_in(fee_config={"bogus": 1}),
    ):
        with pytest.raises(service.TrialInvalid):
            await service.create_trial(OWNER, bad, db_module=db)

    for required in ("initial_capital", "slippage_bps", "impact_bps"):
        missing = trial_in()
        missing.pop(required)
        with pytest.raises(service.TrialInvalid, match=required):
            await service.create_trial(OWNER, missing, db_module=db)


@pytest.mark.asyncio
async def test_load_gate_config_reads_private_asset_and_newer_wins(monkeypatch):
    async def active(owner_id, *, as_of=None, scope=None):
        assert scope == service.GATE_POLICY_SCOPE
        # active_policies is newest first; the newer asset overrides the older
        # and an older layer that fails validation (confidence > 1) is skipped.
        return [
            {
                "asset_id": "a", "version": {"version_no": 2},
                "structured": {
                    "L4": {"max_parallel_positions": 7},
                    "L1": {"confidence": 0.9},
                }
            },
            {
                "structured": {
                    "L4": {"max_parallel_positions": 4},
                    "L1": {"confidence": 1.5},
                }
            },
        ]

    monkeypatch.setattr("src.server.services.private_assets.active_policies", active)
    record = AsyncMock()
    monkeypatch.setattr("src.server.services.private_assets.record_usage", record)
    overrides = await service.load_gate_config(OWNER)
    record.assert_awaited_once_with(
        OWNER, "a", version_no=2, used_by="validation:gates"
    )
    # newer asset wins per key; unknown layer keys are dropped; invalid layers skip
    assert overrides == {"L4": {"max_parallel_positions": 7}, "L1": {"confidence": 0.9}}
    from src.packs.finance.validation import merge_config

    merged = merge_config(overrides)
    assert merged["L4"]["max_parallel_positions"] == 7
    assert "max_new_risk_per_position" not in merged["L4"]
    assert merged["L1"]["confidence"] == 0.9


def test_fee_schedule_from_config_builds_and_validates():
    default = service.fee_schedule_from_config({})
    custom = service.fee_schedule_from_config(
        {
            "effective_date": "2026-01-15",
            "source": "custom",
            "us_stock": {"commission_per_share": "0.01", "commission_min": "1"},
            "us_option": {
                "orf_schedule": [["2026-01-15", "0.02"]],
            },
        }
    )
    assert default == service.DEFAULT_FEE_SCHEDULE
    assert custom.us_stock.commission_per_share == service.Decimal("0.01")
    assert custom.effective_date == date(2026, 1, 15)
    assert custom.us_option.orf_schedule[0][1] == service.Decimal("0.02")
    with pytest.raises(service.TrialInvalid):
        service.fee_schedule_from_config({"us_stock": {"nope": 1}})


@pytest.mark.asyncio
async def test_run_records_layers_verdict_and_marks_missing_l2_l4_insufficient():
    db = FakeDb()
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    run = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, db_module=db
    )
    assert run["status"] == "completed"
    assert run["run_no"] == 1
    assert run["error"] is None
    assert run["finished_at"] is not None
    assert run["metrics"]["n_trades"] > 0
    assert run["metrics"]["strategy_returns"]
    layers = run["layers"]
    assert layers["L0"]["status"] == "pass"
    assert layers["L2"]["status"] == "insufficient"
    assert (
        "trials_count" in layers["L2"]["gaps"]
        or "trials_missing" in layers["L2"]["gaps"]
    )
    assert layers["L4"]["status"] == "insufficient"
    assert "paper_missing" in layers["L4"]["gaps"]
    assert layers["passed"] is False
    assert run["verdict"]["overall"] == "insufficient"
    assert run["verdict"]["passed"] is False
    assert run["verdict"]["insufficient_layers"] == ["L2", "L4"]
    assert run["verdict"]["reasons"]
    # Not passed: stays in validation, never promoted.
    assert db.trials[trial["id"]]["state"] == "backtesting"

    second = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, db_module=db
    )
    assert second["run_no"] == 2
    stored = await service.get_trial(OWNER, trial["id"], db_module=db)
    assert [r["run_no"] for r in stored["runs"]] == [2, 1]


@pytest.mark.asyncio
async def test_family_trials_and_policy_config_let_all_layers_pass_to_validated(
    monkeypatch,
):
    db = FakeDb()
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[{"structured": LOOSE_CONFIG}]),
    )
    trial = await service.create_trial(
        OWNER, trial_in(benchmark="BENCH.HK"), db_module=db
    )
    first = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, paper=PAPER, db_module=db
    )
    assert first["status"] == "completed"
    # Only one trial in the family yet: L2 is insufficient, everything else passes.
    assert first["layers"]["L2"]["status"] == "insufficient"
    assert first["layers"]["L1"]["passed"] is True
    assert first["layers"]["L3"]["passed"] is True
    assert first["layers"]["L4"]["passed"] is True
    assert db.trials[trial["id"]]["state"] == "backtesting"

    other = await service.create_trial(
        OWNER,
        trial_in(
            benchmark="BENCH.HK",
            params={**TREND_PARAMS, "lookback": 10, "ma_window": 10},
        ),
        db_module=db,
    )
    second = await service.run_trial(
        OWNER, other["id"], bars_provider=bars_provider, paper=PAPER, db_module=db
    )
    assert second["layers"]["L2"]["status"] == "pass", second["layers"]["L2"]
    assert second["verdict"]["overall"] == "pass"
    assert service.propose_once.await_args.kwargs["kind"] == "strategy_version"
    assert second["verdict"]["passed"] is True
    assert second["verdict"]["insufficient_layers"] == []
    assert db.trials[other["id"]]["state"] == "validated"


@pytest.mark.asyncio
async def test_run_trial_fills_real_provenance_and_buy_and_hold_benchmark(monkeypatch):
    db = FakeDb()
    captured: dict = {}
    real_evaluate = service.evaluate_layers

    def capture(candidate, config=None):
        captured.update(candidate)
        return real_evaluate(candidate, config)

    monkeypatch.setattr(service, "evaluate_layers", capture)
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    run = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, db_module=db
    )
    assert run["status"] == "completed", run
    bars = [
        bar
        for bar in make_bars()
        if "2026-01-02" <= bar["time_key"][:10] <= "2026-06-30"
    ]
    expected_bench = bars[-1]["close"] / bars[0]["close"] - 1.0
    data = captured["data"]
    assert data["source_time"] == bars[-1]["time_key"] + "T08:00:00+00:00"
    assert data["decision_time"] >= data["source_time"]
    assert data["adjusted_prices"] is True
    assert data["calendar_consistent"] is True
    assert data["future_fields"] == []
    source = data["sources"][0]
    assert source["source_time"] == bars[-1]["time_key"] + "T08:00:00+00:00"
    assert source["decision_time"] == data["decision_time"]
    assert "bars_provider" in source["name"]
    assert "benchmark_return" not in captured
    for trade in captured["trades"]:
        assert trade["benchmark_return"] == pytest.approx(trade["gross_return"])
    assert run["metrics"]["benchmark_return"] == pytest.approx(expected_bench)
    assert run["metrics"]["benchmark_basis"] == {"TEST.HK": "buy_and_hold:TEST.HK"}
    assert run["layers"]["L0"]["passed"] is True
    assert run["layers"]["L1"]["metrics"]["worst_tail_mean"] < 0


@pytest.mark.asyncio
async def test_run_trial_missing_benchmark_is_insufficient_not_zero():
    db = FakeDb()
    trial = await service.create_trial(
        OWNER, trial_in(benchmark="MISSING.HK"), db_module=db
    )
    run = await service.run_trial(
        OWNER,
        trial["id"],
        bars_provider=bars_provider,
        config=LOOSE_CONFIG,
        db_module=db,
    )
    assert run["status"] == "completed", run
    l1 = run["layers"]["L1"]
    assert "benchmark_missing" in l1["gaps"]
    assert l1["metrics"]["worst_tail_mean"] is None
    assert l1["status"] == "insufficient"
    assert "L1" in run["verdict"]["insufficient_layers"]
    assert run["metrics"]["benchmark_return"] is None
    assert run["metrics"]["benchmark_missing"] == ["TEST.HK"]


@pytest.mark.asyncio
async def test_run_trial_benchmark_by_market_overrides_and_passes_l1():
    db = FakeDb()
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    run = await service.run_trial(
        OWNER,
        trial["id"],
        bars_provider=bars_provider,
        config=LOOSE_CONFIG,
        benchmark_by_market={"HK": "BENCH.HK"},
        db_module=db,
    )
    assert run["status"] == "completed", run
    assert run["metrics"]["benchmark_return"] == pytest.approx(0.0)
    assert run["metrics"]["benchmark_basis"] == {"TEST.HK": "buy_and_hold:BENCH.HK"}
    assert run["layers"]["L0"]["passed"] is True
    assert run["layers"]["L1"]["passed"] is True, run["layers"]["L1"]


@pytest.mark.asyncio
async def test_run_trial_unadjusted_off_calendar_bars_fail_l0():
    db = FakeDb()

    def unadjusted(symbol, start, end):
        return [
            {**bar, "autype": "NONE", "time_key": "2026-01-03"}
            if i == 0
            else {**bar, "autype": "NONE"}
            for i, bar in enumerate(make_bars(symbol))
        ]

    trial = await service.create_trial(OWNER, trial_in(), db_module=db)
    run = await service.run_trial(
        OWNER, trial["id"], bars_provider=unadjusted, db_module=db
    )
    assert run["status"] == "completed", run
    l0 = run["layers"]["L0"]
    assert l0["passed"] is False
    assert "adjusted_prices" in l0["gaps"]
    assert "calendar_consistent" in l0["gaps"]


@pytest.mark.asyncio
async def test_multi_symbol_splits_capital_and_records_per_symbol():
    db = FakeDb()
    trial = await service.create_trial(
        OWNER,
        trial_in(symbols=["AAA.HK", "BBB.HK"], initial_capital=200_000.0),
        db_module=db,
    )
    run = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, db_module=db
    )
    assert run["status"] == "completed"
    per_symbol = run["metrics"]["per_symbol"]
    assert set(per_symbol) == {"AAA.HK", "BBB.HK"}
    assert run["metrics"]["n_trades"] == sum(m["n_trades"] for m in per_symbol.values())
    assert run["metrics"]["total_net_pnl"] == pytest.approx(
        sum(m["total_net_pnl"] for m in per_symbol.values())
    )
    assert run["layers"]["L1"]["metrics"]["trades"] == run["metrics"]["n_trades"]


@pytest.mark.asyncio
async def test_failed_run_is_stored_and_owner_isolation(monkeypatch):
    db = FakeDb()
    trial = await service.create_trial(OWNER, trial_in(), db_module=db)

    def broken(symbol, start, end):
        raise RuntimeError("provider down")

    failed = await service.run_trial(
        OWNER, trial["id"], bars_provider=broken, db_module=db
    )
    assert failed["status"] == "failed"
    assert failed["run_no"] == 1
    assert "provider down" in failed["error"]
    assert failed["finished_at"] is not None
    # The failed attempt is kept, and the next run gets the next number.
    ok = await service.run_trial(
        OWNER, trial["id"], bars_provider=bars_provider, db_module=db
    )
    assert ok["run_no"] == 2 and ok["status"] == "completed"
    assert len(db.runs) == 2

    with pytest.raises(service.TrialForbidden):
        await service.get_trial(OTHER, trial["id"], db_module=db)
    with pytest.raises(service.TrialForbidden):
        await service.run_trial(
            OTHER, trial["id"], bars_provider=bars_provider, db_module=db
        )
    with pytest.raises(service.TrialNotFound):
        await service.get_trial(OTHER, str(uuid.uuid4()), db_module=db)
    with pytest.raises(service.TrialNotFound):
        await service.get_trial(OWNER, "not-a-uuid", db_module=db)


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


@pytest.mark.asyncio
async def test_api_routes_scope_to_owner_and_map_errors(api_app, monkeypatch):
    trial_row = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "t",
        "template": "trend",
        "params": {},
        "symbols": ["TEST.HK"],
        "start_date": date(2026, 1, 2),
        "end_date": date(2026, 6, 30),
        "initial_capital": 100_000.0,
        "fee_config": {},
        "slippage_bps": 0.0,
        "impact_bps": 0.0,
        "state": "validated",
        "family_id": None,
        "created_at": NOW,
        "updated_at": NOW,
        "runs": [
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "trial_id": "11111111-1111-1111-1111-111111111111",
                "run_no": 1,
                "status": "completed",
                "metrics": {"n_trades": 2},
                "layers": {"L0": {"status": "pass"}},
                "verdict": {"overall": "fail", "reasons": ["x"]},
                "error": None,
                "created_at": NOW,
                "finished_at": NOW,
            }
        ],
    }
    monkeypatch.setattr(service, "list_trials", AsyncMock(return_value=[trial_row]))
    monkeypatch.setattr(service, "get_trial", AsyncMock(return_value=trial_row))
    monkeypatch.setattr(service, "create_trial", AsyncMock(return_value=trial_row))
    monkeypatch.setattr(
        service, "run_trial", AsyncMock(return_value=trial_row["runs"][0])
    )

    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        listed = await client.get("/api/v1/validation/trials")
        assert listed.status_code == 200
        assert len(listed.json()["trials"]) == 1
        assert service.list_trials.await_args.kwargs["state"] is None

        detail = await client.get(f"/api/v1/validation/trials/{trial_row['id']}")
        assert detail.status_code == 200
        assert detail.json()["runs"][0]["run_no"] == 1
        assert service.get_trial.await_args.args[0] == OWNER

        created = await client.post(
            "/api/v1/validation/trials",
            json={
                "name": "t",
                "template": "trend",
                "params": TREND_PARAMS,
                "symbols": ["TEST.HK"],
                "start_date": "2026-01-02",
                "end_date": "2026-06-30",
                "initial_capital": 100_000.0,
                "slippage_bps": 0.0,
                "impact_bps": 0.0,
            },
        )
        assert created.status_code == 200
        assert service.create_trial.await_args.args[0] == OWNER

        ran = await client.post(f"/api/v1/validation/trials/{trial_row['id']}/run")
        assert ran.status_code == 200
        assert ran.json()["status"] == "completed"
        assert service.run_trial.await_args.args[0] == OWNER

    # Another owner's trial is 403; a missing one 404; malformed input 422.
    monkeypatch.setattr(
        service, "get_trial", AsyncMock(side_effect=service.TrialForbidden())
    )
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (
            await client.get(f"/api/v1/validation/trials/{trial_row['id']}")
        ).status_code == 403
    monkeypatch.setattr(
        service, "get_trial", AsyncMock(side_effect=service.TrialNotFound())
    )
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        assert (
            await client.get(f"/api/v1/validation/trials/{trial_row['id']}")
        ).status_code == 404
    monkeypatch.setattr(
        service, "create_trial", AsyncMock(side_effect=service.TrialInvalid("bad"))
    )
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        bad = await client.post(
            "/api/v1/validation/trials",
            json={
                "name": "t",
                "template": "nope",
                "params": TREND_PARAMS,
                "symbols": ["TEST.HK"],
                "start_date": "2026-01-02",
                "end_date": "2026-06-30",
                "initial_capital": 100_000.0,
                "slippage_bps": 0.0,
                "impact_bps": 0.0,
            },
        )
        assert bad.status_code == 422

    # A computer token may read but not create or run.
    service.create_trial.reset_mock()
    service.run_trial.reset_mock()
    api_app.dependency_overrides[get_principal] = lambda: _principal(OWNER, "computer")
    monkeypatch.setattr(service, "create_trial", AsyncMock(return_value=trial_row))
    monkeypatch.setattr(
        service, "run_trial", AsyncMock(return_value=trial_row["runs"][0])
    )
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        refused_create = await client.post(
            "/api/v1/validation/trials",
            json={
                "name": "t",
                "template": "trend",
                "params": TREND_PARAMS,
                "symbols": ["TEST.HK"],
                "start_date": "2026-01-02",
                "end_date": "2026-06-30",
                "initial_capital": 100_000.0,
                "slippage_bps": 0.0,
                "impact_bps": 0.0,
            },
        )
        assert refused_create.status_code == 403
        refused_run = await client.post(
            f"/api/v1/validation/trials/{trial_row['id']}/run"
        )
        assert refused_run.status_code == 403
    service.run_trial.assert_not_awaited()
    service.create_trial.assert_not_awaited()


@pytest.mark.asyncio
async def test_regression_cutoff_and_duplicate_runs():
    db = FakeDb()
    t = await service.create_trial(OWNER, trial_in(benchmark="BENCH.HK"), db_module=db)
    for _ in range(2):
        row = await service.run_trial(
            OWNER,
            t["id"],
            bars_provider,
            config=LOOSE_CONFIG,
            as_of=datetime(2026, 6, 30, 7, tzinfo=UTC),
            db_module=db,
        )
    assert row["status"] == "completed", row["error"]
    assert max(row["metrics"]["daily_returns"]) == "2026-06-29"
    assert row["layers"]["L2"]["metrics"]["n_trials"] == 1
    assert row["metrics"]["attempts"] == 2


@pytest.mark.asyncio
async def test_default_store_and_policy_use_same_aware_clock(monkeypatch):
    db = FakeDb()
    at = datetime.fromisoformat("2026-12-31T01:00:00+08:00")
    trial = await service.create_trial(
        OWNER,
        trial_in(
            symbols=["US.AAPL"],
            start_date=date(2026, 12, 28),
            end_date=date(2027, 1, 1),
        ),
        db_module=db,
    )

    def load(code, start, end, *, as_of):
        assert as_of == at and end == "2026-12-29"
        return [
            {"time_key": f"2026-12-{day}", "open": 10.0, "close": 10.0, "autype": "qfq"}
            for day in (28, 29, 30)
        ]

    monkeypatch.setattr("mcp_servers.futu_opend.history_store.load_bars", load)
    policies = AsyncMock(return_value=[])
    monkeypatch.setattr("src.server.services.private_assets.active_policies", policies)
    result = await service.run_trial(OWNER, trial["id"], as_of=at, db_module=db)
    assert result["status"] == "completed", result["error"]
    assert policies.await_args.kwargs["as_of"] == at
    assert result["metrics"]["sources"][0]["source_time"] == "2026-12-29T21:00:00+00:00"
    assert list(result["metrics"]["daily_returns"]) == ["2026-12-28", "2026-12-29"]
    with pytest.raises(service.TrialInvalid, match="timezone"):
        await service.run_trial(
            OWNER, trial["id"], as_of=at.replace(tzinfo=None), db_module=db
        )


@pytest.mark.asyncio
async def test_common_sessions_and_holding_interval_gap(monkeypatch):
    db = FakeDb()
    t = await service.create_trial(OWNER, trial_in(benchmark="BENCH.HK"), db_module=db)
    db.list_family_series = AsyncMock(
        return_value=[
            {
                "version": "previous",
                "daily": {"2026-01-05": 0.02, "2026-01-06": 0.04, "2025-01-01": 0.1},
            }
        ]
    )
    bench = flat_bars()
    bench.pop(25)
    row = await service.run_trial(
        OWNER,
        t["id"],
        lambda code, *_: bench if code == "BENCH.HK" else make_bars(),
        config=LOOSE_CONFIG,
        db_module=db,
    )
    assert row["metrics"]["common_days"] == ["2026-01-05", "2026-01-06"]
    assert row["layers"]["L2"]["metrics"]["periods"] == 2
    assert row["layers"]["L1"]["status"] == "insufficient"
    assert "missing benchmark" in row["metrics"]["benchmark_gaps"]["TEST.HK"][0]


def test_create_schema_rejects_bad_windows_and_bare_market():
    from src.server.models.strategy_trials import TrialCreateIn

    for data in [
        trial_in(symbols=["AAPL"]),
        trial_in(params={**TREND_PARAMS, "ma_window": 0}),
    ]:
        with pytest.raises(ValueError):
            TrialCreateIn.model_validate(data)
        with pytest.raises(service.TrialInvalid):
            service.validate_trial(data)
    assert service._market_of("AAPL.XNAS") == "US"


@pytest.mark.asyncio
async def test_failure_to_settle_does_not_overwrite_results_with_empty_failure():
    db = FakeDb()
    t = await service.create_trial(OWNER, trial_in(), db_module=db)
    db.finish_run = AsyncMock(side_effect=RuntimeError("storage unavailable"))
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await service.run_trial(
            OWNER, t["id"], bars_provider, config=LOOSE_CONFIG, db_module=db
        )
    db.finish_run.assert_awaited_once()
    assert db.finish_run.await_args.kwargs["metrics"]["daily_returns"]


@pytest.mark.asyncio
async def test_whole_family_sweep():
    rows = await service.run_sweep(
        OWNER,
        trial_in(),
        {"min_return": [0.01, 0.02]},
        bars_provider=bars_provider,
        db_module=FakeDb(),
        config={},
    )
    assert len(rows) == 2
    for row in rows:
        assert row["metrics"]["parameter_versions"] == 2
        assert not row["verdict"]["passed"]


@pytest.mark.asyncio
async def test_failed_sweep_keeps_all_runs():
    db = FakeDb()
    rows = await service.run_sweep(
        OWNER,
        trial_in(),
        {"min_return": [0.01, 0.02], "lookback": [2, 4]},
        bars_provider=lambda *_: [],
        db_module=db,
        config={},
    )
    assert len(rows) == 4 and all(r["status"] == "failed" for r in rows)
    assert len({db.trials[r["trial_id"]]["family_id"] for r in rows}) == 1


@pytest.mark.asyncio
async def test_rotation_cannot_select_its_own_past(monkeypatch):
    source = AsyncMock(
        return_value={
            "created_at": NOW,
            "status": "done",
            "items": [{"rank": 1, "code": "US.AAPL"}],
        }
    )
    monkeypatch.setattr("src.server.database.rotation.get_run", source)
    spec = trial_in()
    del spec["symbols"]
    with pytest.raises(service.TrialInvalid, match="precede"):
        await service.run_sweep(
            OWNER, spec, {"min_return": [0.01]}, rotation_id="late", db_module=FakeDb()
        )


@pytest.mark.asyncio
async def test_sweep_proposal_dedup_and_paper_db(monkeypatch, no_policies):
    from unittest.mock import MagicMock

    db = FakeDb()
    monkeypatch.setattr(service, "propose_once", no_policies)
    conn = MagicMock()
    cursor = AsyncMock()
    existing = set()

    async def execute(sql, args):
        if sql.startswith("SELECT 1"):
            cursor.fetchone.return_value = (1,) if args in existing else None
            existing.add(args)
        return cursor

    conn.execute = execute
    monkeypatch.setattr(
        "src.server.database.pool.get_db_connection",
        lambda: MagicMock(__aenter__=AsyncMock(return_value=conn)),
    )
    proposal = AsyncMock()
    from src.server.services import paper_trials
    from tests.unit.server.services.test_paper_trials import FakePaperDb

    paper_db = FakePaperDb()
    create_paper = paper_trials.create_trial

    async def store_paper(owner, fields, *, db_module, strategy_version):
        assert db_module is db
        paper_db.strategy_trial_owners[fields["strategy_trial_id"]] = owner
        return await create_paper(
            owner, fields, db_module=paper_db, strategy_version=strategy_version
        )

    monkeypatch.setattr("src.server.services.private_assets.create_proposal", proposal)
    monkeypatch.setattr("src.server.services.paper_trials.create_trial", store_paper)
    evaluate = service.evaluate_layers
    monkeypatch.setattr(
        service,
        "evaluate_layers",
        lambda candidate, config: evaluate(dict(candidate, paper=PAPER), config),
    )
    first = await service.create_trial(
        OWNER, trial_in(benchmark="BENCH.HK"), db_module=db
    )
    await service.run_trial(
        OWNER, first["id"], bars_provider, config=LOOSE_CONFIG, db_module=db
    )
    for _ in range(2):
        rows = await service.run_sweep(
            OWNER,
            trial_in(benchmark="BENCH.HK"),
            {"ma_window": [10], "lookback": [10]},
            bars_provider=bars_provider,
            db_module=db,
            config=LOOSE_CONFIG,
            paper_account_id=123,
        )
        passed = [r for r in rows if r["verdict"]["passed"]]
        assert passed
        for run in passed:
            paper = paper_db.trials[run["paper_trial_id"]]
            assert paper["strategy_trial_id"] == run["trial_id"]
            assert paper["params"]["strategy_version"] == run["metrics"]["version"]
            assert paper["params"]["linked_at"] == paper["started_at"].isoformat()
    assert proposal.await_count == len(passed)
    assert proposal.await_args.kwargs["kind"] == "strategy_version"
    assert proposal.await_args.kwargs["created_by"] == "system"

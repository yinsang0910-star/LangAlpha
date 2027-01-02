"""Runtime risk overlay: pure evaluation, asset loading, cycle integration.

All data is synthetic; no broker, no database, no network.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest

from src.server.services import autopilot as service
from src.server.services import autopilot_risk as risk
from src.server.services import paper_trials as paper_service
from src.server.services import policy_evaluator, private_assets, rotation as rotation_service
from tests.unit.server.services.test_autopilot import (
    AS_OF,
    CONFIG,
    OWNER,
    OTHER,
    FakeAdapter,
    FakeAutopilotDb,
    FakePaperLedger,
    FakeRotationDb,
    snapshot,
)

pytestmark = pytest.mark.pack("finance")


@pytest.fixture
def env(monkeypatch):
    db = FakeAutopilotDb()
    rotation_db = FakeRotationDb()
    paper_db = FakePaperLedger()
    monkeypatch.setattr(service, "_db", lambda: db)
    monkeypatch.setattr(rotation_service, "_db", lambda: rotation_db)
    monkeypatch.setattr(paper_service, "_db", lambda: paper_db)

    async def no_policies(owner_id: str, as_of):
        return []

    async def no_risk_assets(owner_id: str, **kwargs):
        return []

    monkeypatch.setattr(policy_evaluator, "_load_policies", no_policies)
    monkeypatch.setattr(private_assets, "active_policies", no_risk_assets)
    return {"db": db, "rotation_db": rotation_db, "paper_db": paper_db}


def _held(code: str = "AAA.US", qty: float = 20.0, cost: float = 10.0, **extra) -> dict:
    return {"code": code, "qty": qty, "cost_price": cost, **extra}


# -- config -----------------------------------------------------------------


def test_validate_config_normalizes_and_rejects_bad_shapes():
    assert risk.validate_config({}) == {}
    assert risk.validate_config(
        {"stop_loss_pct": 0.05, "max_holding_days": 10, "max_drawdown_halt_all": True}
    ) == {"stop_loss_pct": 0.05, "max_holding_days": 10, "max_drawdown_halt_all": True}
    for bad in (
        [],
        {"unknown": 1},
        {"stop_loss_pct": 0},
        {"stop_loss_pct": 1.5},
        {"stop_loss_pct": True},
        {"take_profit_pct": "0.1"},
        {"daily_drawdown_pct": -0.1},
        {"max_drawdown_pct": 0},
        {"max_holding_days": 0},
        {"max_holding_days": 1.5},
        {"max_drawdown_halt_all": "yes"},
    ):
        with pytest.raises(risk.RiskInvalid):
            risk.validate_config(bad)


@pytest.mark.asyncio
async def test_load_risk_config_scopes_to_owner_and_returns_none_when_absent(monkeypatch):
    calls: list[tuple] = []
    assets = {
        OWNER: [{"version": {"structured": {"stop_loss_pct": 0.05}}}],
        OTHER: [],
    }

    async def active(owner_id: str, **kwargs):
        calls.append((owner_id, kwargs.get("scope")))
        return assets[owner_id]

    monkeypatch.setattr(private_assets, "active_policies", active)
    assert await risk.load_risk_config(OWNER, as_of=AS_OF) == {"stop_loss_pct": 0.05}
    assert await risk.load_risk_config(OTHER, as_of=AS_OF) is None
    assert calls == [(OWNER, {"risk": "limits"}), (OTHER, {"risk": "limits"})]


@pytest.mark.asyncio
async def test_load_risk_config_skips_empty_structured_and_rejects_invalid(monkeypatch):
    async def empty(owner_id: str, **kwargs):
        return [{"version": {"structured": {}}}]

    monkeypatch.setattr(private_assets, "active_policies", empty)
    assert await risk.load_risk_config(OWNER) is None

    async def invalid(owner_id: str, **kwargs):
        return [{"version": {"structured": {"stop_loss_pct": 5}}}]

    monkeypatch.setattr(private_assets, "active_policies", invalid)
    with pytest.raises(risk.RiskInvalid):
        await risk.load_risk_config(OWNER)


# -- pure evaluation --------------------------------------------------------


def test_unconfigured_config_changes_nothing():
    for cfg in (None, {}):
        result = risk.evaluate(
            config=cfg,
            positions=[_held()],
            snapshots=[{"code": "AAA.US", "last_price": 1.0}],
            as_of=AS_OF,
        )
        assert result["status"] == "unconfigured"
        assert result["notes"] == ["risk: unconfigured"]
        assert result["exits"] == []
        assert result["block_opens"] == []
        assert result["block_all"] == []


def test_stop_loss_triggers_only_below_configured_threshold():
    cfg = {"stop_loss_pct": 0.05}
    hit = risk.evaluate(
        config=cfg,
        positions=[_held(cost="10.000")],
        snapshots=[{"code": "AAA.US", "last_price": 9.5}],
        as_of=AS_OF,
    )
    assert [e["symbol"] for e in hit["exits"]] == ["AAA.US"]
    assert "stop_loss" in hit["exits"][0]["reason"]
    miss = risk.evaluate(
        config=cfg,
        positions=[_held(cost="10.000")],
        snapshots=[{"code": "AAA.US", "last_price": 9.6}],
        as_of=AS_OF,
    )
    assert miss["exits"] == []


def test_take_profit_triggers_only_above_configured_threshold():
    cfg = {"take_profit_pct": 0.2}
    hit = risk.evaluate(
        config=cfg,
        positions=[_held()],
        snapshots=[{"code": "AAA.US", "last_price": 12.0}],
        as_of=AS_OF,
    )
    assert "take_profit" in hit["exits"][0]["reason"]
    miss = risk.evaluate(
        config=cfg,
        positions=[_held()],
        snapshots=[{"code": "AAA.US", "last_price": 11.9}],
        as_of=AS_OF,
    )
    assert miss["exits"] == []


def test_no_hardcoded_thresholds_other_than_configured():
    # A 20% loss fires only because 0.2 was configured, not a built-in number.
    held = [_held()]
    price = [{"code": "AAA.US", "last_price": 8.0}]
    assert risk.evaluate(config={"stop_loss_pct": 0.2}, positions=held, snapshots=price, as_of=AS_OF)["exits"]
    assert not risk.evaluate(config={"stop_loss_pct": 0.21}, positions=held, snapshots=price, as_of=AS_OF)["exits"]
    assert not risk.evaluate(config={"take_profit_pct": 0.2}, positions=held, snapshots=price, as_of=AS_OF)["exits"]


def test_max_holding_days_triggers_at_configured_days_and_skips_without_date():
    cfg = {"max_holding_days": 30}
    hit = risk.evaluate(
        config=cfg,
        positions=[_held(opened_at=date(2025, 12, 1))],
        snapshots=[],
        as_of=AS_OF,
    )
    assert "max_holding_days" in hit["exits"][0]["reason"]
    miss = risk.evaluate(
        config=cfg,
        positions=[_held(opened_at=date(2025, 12, 20))],
        snapshots=[],
        as_of=AS_OF,
    )
    assert miss["exits"] == []
    unknown = risk.evaluate(config=cfg, positions=[_held()], snapshots=[], as_of=AS_OF)
    assert unknown["exits"] == []
    assert any("no opened_at" in note and "max_holding_days" in note for note in unknown["notes"])


def test_missing_cost_price_is_noted_and_position_entries_is_the_fallback():
    cfg = {"stop_loss_pct": 0.05}
    row = {"code": "AAA.US", "qty": 20.0}
    price = [{"code": "AAA.US", "last_price": 9.0}]
    bare = risk.evaluate(config=cfg, positions=[row], snapshots=price, as_of=AS_OF)
    assert bare["exits"] == []
    assert any("no cost_price" in note for note in bare["notes"])
    entered = risk.evaluate(
        config={**cfg, "max_holding_days": 5},
        positions=[row],
        snapshots=price,
        as_of=AS_OF,
        position_entries={"AAA.US": {"cost_price": 10.0, "opened_at": "2025-12-01"}},
    )
    reasons = entered["exits"][0]["reasons"]
    assert any("stop_loss" in r for r in reasons)
    assert any("max_holding_days" in r for r in reasons)
    # The broker row's own cost_price wins over the injected entry.
    row_wins = risk.evaluate(
        config=cfg,
        positions=[_held(cost=10.0)],
        snapshots=price,
        as_of=AS_OF,
        position_entries={"AAA.US": 20.0},
    )
    assert row_wins["exits"][0]["symbol"] == "AAA.US"


def test_daily_drawdown_blocks_opens_only_and_needs_day_open_equity():
    cfg = {"daily_drawdown_pct": 0.03}
    series = [
        {"date": date(2026, 1, 9), "equity": 2000.0},
        {"date": date(2026, 1, 10), "equity": 1000.0},
        {"date": date(2026, 1, 10), "equity": 960.0},
    ]
    hit = risk.evaluate(config=cfg, as_of=AS_OF, equity_series=series)
    assert hit["status"] == "active"
    assert hit["block_opens"] == ["daily_drawdown: 4.00% >= 3.00%"]
    assert hit["block_all"] == []
    miss = risk.evaluate(
        config=cfg,
        as_of=AS_OF,
        equity_series=[{"date": AS_OF, "equity": 1000.0}, {"date": AS_OF, "equity": 980.0}],
    )
    assert miss["block_opens"] == []
    no_day_point = risk.evaluate(
        config=cfg,
        as_of=AS_OF,
        equity_series=[{"date": date(2026, 1, 9), "equity": 1000.0}],
    )
    assert no_day_point["block_opens"] == []
    assert any("no day-open equity" in note for note in no_day_point["notes"])
    no_data = risk.evaluate(config=cfg, as_of=AS_OF)
    assert no_data["block_opens"] == []
    assert any("no equity data" in note for note in no_data["notes"])


def test_max_drawdown_uses_recorded_peak_and_halt_all_is_config_driven():
    series = [
        {"date": date(2026, 1, 1), "equity": 1000.0},
        {"date": date(2026, 1, 10), "equity": 800.0},
    ]
    opens_only = risk.evaluate(
        config={"max_drawdown_pct": 0.1}, as_of=AS_OF, equity_series=series
    )
    assert opens_only["block_opens"] == ["max_drawdown: 20.00% >= 10.00%"]
    assert opens_only["block_all"] == []
    halted = risk.evaluate(
        config={"max_drawdown_pct": 0.1, "max_drawdown_halt_all": True},
        as_of=AS_OF,
        equity_series=series,
    )
    assert halted["block_all"] == ["max_drawdown: 20.00% >= 10.00% (halt_all)"]
    under = risk.evaluate(
        config={"max_drawdown_pct": 0.25}, as_of=AS_OF, equity_series=series
    )
    assert under["block_opens"] == []


# -- cycle integration ------------------------------------------------------


def _mock_rotation(monkeypatch, items):
    rotate = AsyncMock(return_value={"items": items})
    monkeypatch.setattr(rotation_service, "run_rotation", rotate)
    return rotate


@pytest.mark.asyncio
async def test_cycle_unconfigured_records_note_without_changing_orders(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "enter", "code": "AAA.US"}])
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        adapter=adapter,
    )
    assert result["summary"]["risk"]["status"] == "unconfigured"
    assert result["summary"]["risk"]["notes"] == ["risk: unconfigured"]
    assert [o["side"] for o in result["orders"]] == ["BUY"]
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "risk_cfg,price,cost,opened,expected_reason",
    [
        ({"stop_loss_pct": 0.05}, 9.0, 10.0, None, "stop_loss"),
        ({"take_profit_pct": 0.2}, 12.5, 10.0, None, "take_profit"),
        ({"max_holding_days": 30}, 10.0, 10.0, date(2025, 12, 1), "max_holding_days"),
    ],
)
async def test_cycle_position_rule_produces_one_sell(
    env, monkeypatch, risk_cfg, price, cost, opened, expected_reason
):
    _mock_rotation(monkeypatch, [{"action": "hold", "code": "AAA.US"}])
    position = _held(cost=cost, **({"opened_at": opened} if opened else {}))
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=price)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[position],
        adapter=adapter,
        risk_config=risk_cfg,
    )
    assert result["summary"]["risk"]["status"] == "active"
    assert expected_reason in result["summary"]["risk"]["exits"][0]["reason"]
    assert [(o["symbol"], o["side"], o["action"], float(o["qty"])) for o in result["orders"]] == [
        ("AAA.US", "SELL", "exit", 20.0)
    ]
    assert [(c["trd_side"], c["qty"]) for c in adapter.calls] == [("SELL", 20.0)]


@pytest.mark.asyncio
async def test_cycle_daily_drawdown_skips_new_buy_but_keeps_sell(env, monkeypatch):
    _mock_rotation(
        monkeypatch,
        [{"action": "enter", "code": "AAA.US"}, {"action": "exit", "code": "BBB.US"}],
    )
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[
            snapshot("AAA.US", last_price=10.0),
            snapshot("BBB.US", last_price=10.0),
        ],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held(code="BBB.US", cost=10.0)],
        equity_series=[
            {"date": AS_OF, "equity": 1000.0},
            {"date": AS_OF, "equity": 960.0},
        ],
        adapter=adapter,
        risk_config={"daily_drawdown_pct": 0.03},
    )
    assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("BBB.US", "SELL")]
    skipped = result["summary"]["skipped_intents"]
    assert any(
        item["symbol"] == "AAA.US" and "daily_drawdown" in item["reason"] for item in skipped
    )
    assert result["summary"]["risk"]["block_opens"] == ["daily_drawdown: 4.00% >= 3.00%"]
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("halt_all", [False, True])
async def test_cycle_max_drawdown_halts_opens_and_halt_all_also_stops_sells(
    env, monkeypatch, halt_all
):
    _mock_rotation(
        monkeypatch,
        [{"action": "enter", "code": "AAA.US"}, {"action": "exit", "code": "BBB.US"}],
    )
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[
            snapshot("AAA.US", last_price=10.0),
            snapshot("BBB.US", last_price=10.0),
        ],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held(code="BBB.US", cost=10.0)],
        equity_series=[
            {"date": date(2026, 1, 1), "equity": 1000.0},
            {"date": AS_OF, "equity": 800.0},
        ],
        adapter=adapter,
        risk_config={
            "max_drawdown_pct": 0.1,
            "max_drawdown_halt_all": halt_all,
        },
    )
    skipped = result["summary"]["skipped_intents"]
    assert any(item["symbol"] == "AAA.US" and "risk: max_drawdown" in item["reason"] for item in skipped)
    if halt_all:
        assert result["orders"] == []
        assert adapter.calls == []
        assert any(
            item["symbol"] == "BBB.US" and "halt_all" in item["reason"] for item in skipped
        )
    else:
        assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("BBB.US", "SELL")]
        assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_cycle_risk_exit_does_not_duplicate_rotation_exit(env, monkeypatch):
    rotate = _mock_rotation(monkeypatch, [{"action": "exit", "code": "AAA.US"}])
    assert rotate is not None
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=9.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held(cost=10.0)],
        adapter=adapter,
        risk_config={"stop_loss_pct": 0.05},
    )
    assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("AAA.US", "SELL")]
    assert len(adapter.calls) == 1
    deduped = result["summary"]["risk"]["deduped"]
    assert [item["symbol"] for item in deduped] == ["AAA.US"]
    assert "stop_loss" in deduped[0]["reason"]


@pytest.mark.asyncio
async def test_cycle_loads_risk_asset_per_owner(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "hold", "code": "AAA.US"}])
    assets = {
        OWNER: [{"version": {"structured": {"stop_loss_pct": 0.05}}}],
        OTHER: [],
    }
    seen: list[tuple] = []

    async def active(owner_id: str, **kwargs):
        seen.append((owner_id, kwargs.get("scope")))
        return assets[owner_id]

    monkeypatch.setattr(private_assets, "active_policies", active)
    snaps = [snapshot("AAA.US", last_price=9.0)]
    positions = [_held(cost=10.0)]
    owner_orders = FakeAdapter()
    owner_result = await service.sync_cycle(
        OWNER,
        snapshots=snaps,
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=positions,
        adapter=owner_orders,
    )
    other_orders = FakeAdapter()
    other_result = await service.sync_cycle(
        OTHER,
        snapshots=snaps,
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=positions,
        adapter=other_orders,
    )
    assert [(o["side"], o["symbol"]) for o in owner_result["orders"]] == [("SELL", "AAA.US")]
    assert other_result["orders"] == []
    assert other_result["summary"]["risk"]["status"] == "unconfigured"
    assert other_orders.calls == []
    assert seen == [(OWNER, {"risk": "limits"}), (OTHER, {"risk": "limits"})]


@pytest.mark.asyncio
async def test_cycle_loads_ledger_equity_only_when_drawdown_is_configured(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "enter", "code": "AAA.US"}])
    load = AsyncMock(
        return_value=[
            {"date": date(2026, 1, 1), "equity": 1000.0},
            {"date": AS_OF, "equity": 800.0},
        ]
    )
    monkeypatch.setattr(service, "_load_equity_series", load)
    adapter = FakeAdapter()
    blocked = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        adapter=adapter,
        risk_config={"max_drawdown_pct": 0.1},
    )
    assert blocked["orders"] == []
    assert blocked["summary"]["risk"]["block_opens"] == ["max_drawdown: 20.00% >= 10.00%"]
    assert load.await_args.args == (OWNER, "90000001", "SIMULATE")

    load.reset_mock()
    unconfigured = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        adapter=FakeAdapter(),
        risk_config=None,
    )
    assert unconfigured["summary"]["risk"]["status"] == "unconfigured"
    load.assert_not_called()


def test_halt_all_with_daily_drawdown_only_halts_everything():
    series = [
        {"date": AS_OF, "equity": 1000.0},
        {"date": AS_OF, "equity": 960.0},
    ]
    result = risk.evaluate(
        config={"daily_drawdown_pct": 0.03, "max_drawdown_halt_all": True},
        as_of=AS_OF,
        equity_series=series,
    )
    assert result["block_opens"] == ["daily_drawdown: 4.00% >= 3.00%"]
    assert result["block_all"] == ["daily_drawdown: 4.00% >= 3.00% (halt_all)"]
    opens_only = risk.evaluate(
        config={"daily_drawdown_pct": 0.03}, as_of=AS_OF, equity_series=series
    )
    assert opens_only["block_all"] == []


def test_halt_all_alone_is_noted_as_needing_a_threshold():
    result = risk.evaluate(
        config={"max_drawdown_halt_all": True},
        as_of=AS_OF,
        equity_series=[{"date": AS_OF, "equity": 900.0}],
    )
    assert result["block_opens"] == []
    assert result["block_all"] == []
    assert any(
        "max_drawdown_halt_all" in note and "no threshold" in note
        for note in result["notes"]
    )


@pytest.mark.asyncio
async def test_cycle_invalid_risk_asset_is_skipped_not_fatal(env, monkeypatch):
    async def invalid(owner_id: str, **kwargs):
        return [{"version": {"structured": {"stop_loss_pct": 5}}}]

    monkeypatch.setattr(private_assets, "active_policies", invalid)
    _mock_rotation(monkeypatch, [{"action": "enter", "code": "AAA.US"}])
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        adapter=adapter,
    )
    assert result["run"]["status"] == "done"
    assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("AAA.US", "BUY")]
    assert result["summary"]["risk"]["status"] == "invalid"
    assert "invalid config skipped" in result["summary"]["risk"]["notes"][0]


@pytest.mark.asyncio
async def test_cycle_invalid_explicit_risk_config_does_not_block_sells(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "exit", "code": "AAA.US"}])
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=9.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held(cost=10.0)],
        adapter=adapter,
        risk_config={"stop_loss_pct": 5},
    )
    assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("AAA.US", "SELL")]
    assert result["summary"]["risk"]["status"] == "invalid"


def _filled_buy(db, symbol: str, at: datetime, side: str = "BUY") -> None:
    order_id = str(uuid.uuid4())
    db.orders[order_id] = {
        "id": order_id,
        "owner_id": OWNER,
        "run_id": None,
        "symbol": symbol,
        "market": "US",
        "side": side,
        "qty": 20.0,
        "dealt_qty": 20.0,
        "price": 10.0,
        "order_type": "NORMAL",
        "trd_env": "SIMULATE",
        "account_id": "90000001",
        "action": "enter" if side == "BUY" else "exit",
        "state": "filled",
        "policy_verdict": {},
        "futu_order_id": "FUTU-1",
        "error": None,
        "idempotency_key": order_id,
        "paper_recorded_at": None,
        "paper_skipped_at": None,
        "created_at": at,
        "updated_at": datetime(2026, 1, 6, tzinfo=UTC),
        "filled_at": at,
        "decided_at": at,
        "submitted_at": at,
    }


@pytest.mark.asyncio
async def test_cycle_max_holding_days_falls_back_to_latest_filled_buy(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "hold", "code": "AAA.US"}])
    _filled_buy(env["db"], "AAA.US", datetime(2025, 11, 1, tzinfo=UTC))
    _filled_buy(env["db"], "AAA.US", datetime(2025, 12, 1, tzinfo=UTC))
    # A later SELL fill must not reset the holding period.
    _filled_buy(env["db"], "AAA.US", datetime(2026, 1, 5, tzinfo=UTC), side="SELL")
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held()],
        adapter=adapter,
        risk_config={"max_holding_days": 30},
    )
    assert [(o["symbol"], o["side"]) for o in result["orders"]] == [("AAA.US", "SELL")]
    assert "max_holding_days" in result["summary"]["risk"]["exits"][0]["reason"]
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_cycle_max_holding_days_without_any_date_is_noted(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "hold", "code": "AAA.US"}])
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=10.0)],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held()],
        adapter=adapter,
        risk_config={"max_holding_days": 30},
    )
    assert result["orders"] == []
    assert adapter.calls == []
    assert any(
        "no opened_at" in note and "max_holding_days" in note
        for note in result["summary"]["risk"]["notes"]
    )


@pytest.mark.asyncio
async def test_cycle_daily_drawdown_with_halt_all_also_stops_sells(env, monkeypatch):
    _mock_rotation(
        monkeypatch,
        [{"action": "enter", "code": "AAA.US"}, {"action": "exit", "code": "BBB.US"}],
    )
    adapter = FakeAdapter()
    result = await service.sync_cycle(
        OWNER,
        snapshots=[
            snapshot("AAA.US", last_price=10.0),
            snapshot("BBB.US", last_price=10.0),
        ],
        bars_by_code={},
        as_of=AS_OF,
        config=CONFIG,
        positions=[_held(code="BBB.US", cost=10.0)],
        equity_series=[
            {"date": AS_OF, "equity": 1000.0},
            {"date": AS_OF, "equity": 960.0},
        ],
        adapter=adapter,
        risk_config={"daily_drawdown_pct": 0.03, "max_drawdown_halt_all": True},
    )
    assert result["orders"] == []
    assert adapter.calls == []
    assert any(
        item["symbol"] == "BBB.US" and "halt_all" in item["reason"]
        for item in result["summary"]["skipped_intents"]
    )


def test_holding_age_uses_exchange_dates():
    outcome = risk.evaluate(
        config={"max_holding_days": 1},
        positions=[
            {
                "code": "US.AAPL",
                "qty": 1,
                "opened_at": datetime(2026, 12, 30, 23, tzinfo=UTC),
            }
        ],
        snapshots=[],
        as_of=datetime(2026, 12, 31, 2, tzinfo=UTC),
    )
    assert not outcome["exits"]


@pytest.mark.asyncio
async def test_config_stop_without_limits_and_none_opened_at_fallback(env, monkeypatch):
    _mock_rotation(monkeypatch, [{"action": "hold", "code": "AAA.US"}])
    _filled_buy(env["db"], "AAA.US", datetime(2025, 12, 1, tzinfo=UTC))
    result = await service.sync_cycle(
        OWNER,
        snapshots=[snapshot("AAA.US", last_price=8)],
        bars_by_code={},
        as_of=AS_OF,
        config={**CONFIG, "risk": {"stop_pct": 0.05}},
        adapter=FakeAdapter(),
        positions=[_held()],
        position_entries={"AAA.US": {"opened_at": None}},
        risk_config={"max_holding_days": 30},
    )
    reasons = result["summary"]["risk"]["exits"][0]["reasons"]
    assert len(reasons) == 2 and result["orders"][0]["side"] == "SELL"


def test_drawdown_ignores_later_points_on_same_trading_day():
    outcome = risk.evaluate(
        config={"max_drawdown_pct": 0.1},
        snapshots=[{"code": "US.AAPL"}],
        as_of=datetime(2026, 12, 30, 18, tzinfo=UTC),
        equity_series=[
            {"date": datetime(2026, 12, 30, 16, tzinfo=UTC), "equity": 100},
            {"date": datetime(2026, 12, 30, 19, tzinfo=UTC), "equity": 50},
        ],
    )
    assert outcome["block_opens"] == []


@pytest.mark.asyncio
async def test_bad_limit_does_not_hide_valid_limit(monkeypatch, caplog):
    async def active(*args, **kwargs):
        return [
            {"structured": {"stop_loss_pct": 5}},
            {"structured": {"stop_loss_pct": 0.1}},
        ]

    monkeypatch.setattr(private_assets, "active_policies", active)
    assert await risk.load_risk_config(OWNER) == {"stop_loss_pct": 0.1}
    assert "invalid risk:limits" in caplog.text

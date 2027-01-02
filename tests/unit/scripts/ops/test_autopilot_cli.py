"""CLI entry point for aodink_autopilot.py: argument parsing."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, call

import pytest

from scripts.ops import aodink_autopilot
from src.server.services import autopilot as service


def test_parser_parses_each_mode_and_defaults():
    parser = aodink_autopilot.build_parser()
    once = parser.parse_args(["--owner-id", "owner-1", "--once"])
    assert once.owner_id == "owner-1"
    assert once.trigger == "cli"
    assert (
        parser.parse_args(
            ["--owner-id", "owner-1", "--once", "--trigger", "scheduled"]
        ).trigger
        == "scheduled"
    )
    assert once.once is True
    assert once.interval == 300
    assert once.dry_run is False

    loop = parser.parse_args(
        ["--owner-id", "owner-1", "--loop", "--interval", "60", "--dry-run"]
    )
    assert loop.loop is True
    assert loop.interval == 60
    assert loop.dry_run is True

    approve = parser.parse_args(
        ["--owner-id", "owner-1", "--approve", "11111111-1111-1111-1111-111111111111"]
    )
    assert approve.approve == "11111111-1111-1111-1111-111111111111"

    reject = parser.parse_args(["--owner-id", "owner-1", "--reject", "abc"])
    assert reject.reject == "abc"

    reconcile = parser.parse_args(["--owner-id", "owner-1", "--reconcile", "abc"])
    assert reconcile.reconcile == "abc"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--once"], "--owner-id"),
        (["--owner-id", "o"], "one of the arguments"),
        (["--owner-id", "o", "--once", "--loop"], "not allowed with"),
        (["--owner-id", "o", "--once", "--interval", "0"], "--interval must be at least 1"),
        (["--owner-id", "o", "--loop", "--interval", "abc"], "invalid integer"),
    ],
)
def test_parser_errors_are_clear(argv, message, capsys):
    parser = aodink_autopilot.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_main_rejects_dry_run_with_approve_or_reject(capsys):
    for flag in ("--approve", "--reject", "--reconcile"):
        with pytest.raises(SystemExit) as exc:
            aodink_autopilot.main(
                ["--owner-id", "owner-1", flag, "some-id", "--dry-run"]
            )
        assert exc.value.code == 2
        assert "--dry-run cannot be combined" in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [True, False])
async def test_cycle_fetches_account_data_once_per_market_only_when_placing(monkeypatch, place):
    cfg = {
        "enabled": True,
        "symbols": ["US.AAPL", "HK.00700", "US.MSFT"],
        "days": 90,
        "account_id": "123",
        "trd_env": "SIMULATE",
    }
    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    monkeypatch.setattr(aodink_autopilot, "fetch_snapshots", Mock(return_value=[]))
    monkeypatch.setattr(aodink_autopilot, "fetch_daily_bars", Mock(return_value={}))
    monkeypatch.setattr(service, "load_config", AsyncMock(return_value=cfg))
    sync = AsyncMock()
    monkeypatch.setattr(service, "sync_cycle", sync)
    api = Mock()
    api.orders.side_effect = [[{"order_id": 1}], [{"order_id": 2}]]
    api.positions.side_effect = [[{"code": "US.AAPL"}], [{"code": "HK.00700"}]]
    await aodink_autopilot._run_cycle("owner", place=place, adapter=api)
    args = sync.await_args.kwargs
    assert args["place"] is place
    if place:
        expected = [call(123, "SIMULATE", m, refresh_cache=True) for m in ("US", "HK")]
        assert api.orders.call_args_list == api.positions.call_args_list == expected
        assert args["broker_orders"] == [{"order_id": 1}, {"order_id": 2}]
        assert args["positions"] == [{"code": "US.AAPL"}, {"code": "HK.00700"}]
        api.orders.side_effect = OSError("OpenD offline")
        with pytest.raises(OSError, match="OpenD offline"):
            await aodink_autopilot._run_cycle("owner", place=True, adapter=api)
        sync.assert_awaited_once()
    else:
        api.orders.assert_not_called()
        api.positions.assert_not_called()
        assert "broker_orders" not in args and "positions" not in args


@pytest.mark.asyncio
async def test_cycle_includes_account_positions_in_market_data(monkeypatch):
    cfg = {
        "enabled": True,
        "symbols": ["US.AAPL"],
        "days": 90,
        "account_id": "123",
        "trd_env": "SIMULATE",
    }
    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    snaps = Mock(return_value=[])
    bars = Mock(return_value={})
    monkeypatch.setattr(aodink_autopilot, "fetch_snapshots", snaps)
    monkeypatch.setattr(aodink_autopilot, "fetch_daily_bars", bars)
    monkeypatch.setattr(service, "load_config", AsyncMock(return_value=cfg))
    sync = AsyncMock()
    monkeypatch.setattr(service, "sync_cycle", sync)
    api = Mock()
    api.orders.return_value = []
    api.positions.return_value = [
        {"code": " us.tsla ", "qty": 3},
        {"code": "US.AAPL", "qty": 1},
    ]
    await aodink_autopilot._run_cycle("owner", place=True, adapter=api)
    assert snaps.call_args.args[0] == ["US.AAPL", "US.TSLA"]
    assert bars.call_args.args[0] == ["US.AAPL", "US.TSLA"]
    assert sync.await_args.kwargs["positions"] == api.positions.return_value

    cfg["universe"] = {"US": {}}
    api.stock_filter.return_value = [{"code": "US.NEW"}]
    await aodink_autopilot._run_cycle("owner", place=True, adapter=api)
    assert (
        snaps.call_args.args[0]
        == bars.call_args.args[0]
        == ["US.NEW", "US.TSLA", "US.AAPL"]
    )
    api.stock_filter.side_effect = RuntimeError("offline")
    await aodink_autopilot._run_cycle("owner", place=True, adapter=api)
    assert sync.await_args.kwargs["universe_errors"] == {"US": "offline"}
    assert snaps.call_args.args[0] == ["US.AAPL", "US.TSLA"]


@pytest.mark.asyncio
async def test_run_cycles_reconciles_once_then_runs_every_config(monkeypatch, capsys):
    cfg1 = {"enabled": True, "account_id": "90000001", "symbols": ["US.AAPL"]}
    cfg2 = {"enabled": True, "account_id": "90000002", "symbols": ["HK.00700"]}
    order = []

    async def reconcile(owner_id, *, adapter=None, history_cache=None, **kwargs):
        order.append(("reconcile", owner_id))
        if history_cache is not None:
            history_cache[("90000001", "SIMULATE", "US")] = [{"order_id": "H-1"}]
        return []

    async def load_configs(owner_id):
        order.append(("configs", owner_id))
        return [cfg1, cfg2], ["bad-asset: account_id must be an integer account id"]

    async def run_cycle(
        owner_id, *, place, adapter=None, config=None, history_cache=None, **kwargs
    ):
        order.append(("cycle", config["account_id"]))
        if config is cfg1:
            raise RuntimeError("first config broke")
        return {"run": {"id": "r2", "status": "done"}, "summary": {}, "orders": []}

    monkeypatch.setattr(aodink_autopilot, "_reconcile_open_orders", reconcile)
    monkeypatch.setattr(aodink_autopilot, "_load_configs", load_configs)
    monkeypatch.setattr(aodink_autopilot, "_run_cycle", run_cycle)
    results = await aodink_autopilot._run_cycles("owner", place=True, adapter=object())
    assert order == [
        ("configs", "owner"),
        ("reconcile", "owner"),
        ("cycle", "90000001"),
        ("cycle", "90000002"),
    ]
    assert [r["run"]["status"] for r in results] == ["failed", "done"]
    err = capsys.readouterr().err
    assert "first config broke" in err
    assert "skipped invalid config: bad-asset" in err


@pytest.mark.asyncio
async def test_run_cycles_continues_when_reconcile_fails(monkeypatch, capsys):
    cfg = {"enabled": True, "account_id": "90000001", "symbols": ["US.AAPL"]}

    async def broken_reconcile(owner_id, *, adapter=None, history_cache=None, **kwargs):
        raise OSError("OpenD offline")

    async def load_configs(owner_id):
        return [cfg], []

    run_cycle = AsyncMock(
        return_value={"run": {"status": "done"}, "summary": {}, "orders": []}
    )
    monkeypatch.setattr(aodink_autopilot, "_reconcile_open_orders", broken_reconcile)
    monkeypatch.setattr(aodink_autopilot, "_load_configs", load_configs)
    monkeypatch.setattr(aodink_autopilot, "_run_cycle", run_cycle)
    results = await aodink_autopilot._run_cycles("owner", place=True, adapter=object())
    assert [r["run"]["status"] for r in results] == ["done"]
    run_cycle.assert_awaited_once()
    assert "reconcile failed" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_dry_run_skips_reconcile_writes(monkeypatch, capsys):
    cfg = {"enabled": True, "account_id": "90000001", "symbols": ["US.AAPL"]}
    reconcile = AsyncMock(return_value=[])
    run_cycle = AsyncMock(
        return_value={"run": {"status": "done"}, "summary": {}, "orders": []}
    )
    monkeypatch.setattr(aodink_autopilot, "_reconcile_open_orders", reconcile)
    monkeypatch.setattr(
        aodink_autopilot, "_load_configs", AsyncMock(return_value=([cfg], []))
    )
    monkeypatch.setattr(aodink_autopilot, "_run_cycle", run_cycle)
    await aodink_autopilot._run_cycles("owner", place=False, adapter=object())
    reconcile.assert_not_awaited()
    run_cycle.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_cycles_reuses_history_cache_across_round(monkeypatch):
    cfg = {"enabled": True, "account_id": "90000001", "symbols": ["US.AAPL"]}
    cache_seen = {}

    async def reconcile(owner_id, *, adapter=None, history_cache=None, **kwargs):
        cache_seen["reconcile"] = history_cache
        history_cache[("123", "SIMULATE", "US")] = [{"order_id": "H-1"}]
        return []

    async def run_cycle(
        owner_id, *, place, adapter=None, config=None, history_cache=None, **kwargs
    ):
        cache_seen["cycle"] = history_cache
        return {"run": {"status": "done"}, "summary": {}, "orders": []}

    monkeypatch.setattr(aodink_autopilot, "_reconcile_open_orders", reconcile)
    monkeypatch.setattr(
        aodink_autopilot, "_load_configs", AsyncMock(return_value=([cfg], []))
    )
    monkeypatch.setattr(aodink_autopilot, "_run_cycle", run_cycle)
    await aodink_autopilot._run_cycles("owner", place=True, adapter=object())
    assert cache_seen["reconcile"] is cache_seen["cycle"]
    assert cache_seen["cycle"][("123", "SIMULATE", "US")] == [{"order_id": "H-1"}]


@pytest.mark.asyncio
async def test_run_cycle_reuses_cached_order_history(monkeypatch):
    cfg = {
        "enabled": True,
        "symbols": ["US.AAPL"],
        "days": 90,
        "account_id": "123",
        "trd_env": "SIMULATE",
    }
    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    monkeypatch.setattr(aodink_autopilot, "fetch_snapshots", Mock(return_value=[]))
    monkeypatch.setattr(aodink_autopilot, "fetch_daily_bars", Mock(return_value={}))
    sync = AsyncMock(return_value={"run": {"status": "done"}, "summary": {}})
    monkeypatch.setattr(service, "sync_cycle", sync)
    api = Mock()
    api.orders.return_value = []
    api.positions.return_value = []
    cache = {("123", "SIMULATE", "US"): [{"order_id": "CACHED"}]}
    await aodink_autopilot._run_cycle(
        "owner", place=True, adapter=api, config=cfg, history_cache=cache
    )
    api.order_history.assert_not_called()
    assert sync.await_args.kwargs["broker_orders"] == [{"order_id": "CACHED"}]


@pytest.mark.asyncio
async def test_run_cycle_uses_explicit_config_without_loading(monkeypatch):
    cfg = {"enabled": False}

    async def fail(*args, **kwargs):
        raise AssertionError("load_config must not be called")

    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    monkeypatch.setattr(service, "load_config", fail)
    sync = AsyncMock(return_value={"run": {"status": "done"}, "summary": {}})
    monkeypatch.setattr(service, "sync_cycle", sync)
    await aodink_autopilot._run_cycle(
        "owner", place=True, adapter=object(), config=cfg
    )
    assert sync.await_args.kwargs["config"] is cfg


@pytest.mark.asyncio
@pytest.mark.parametrize(("statuses", "code"), [(["done"], 0), (["done", "failed"], 1)])
async def test_once_returns_nonzero_when_any_config_fails(monkeypatch, statuses, code):
    results = [{"run": {"status": status}} for status in statuses]
    monkeypatch.setattr(
        aodink_autopilot, "_run_cycles", AsyncMock(return_value=results)
    )
    monkeypatch.setattr(
        aodink_autopilot, "_print_result", lambda result: None
    )
    args = aodink_autopilot.build_parser().parse_args(
        ["--owner-id", "owner", "--once"]
    )
    assert await aodink_autopilot.run(args) == code


def test_print_result_prints_one_risk_line_with_notes(capsys):
    aodink_autopilot._print_result(
        {
            "run": {"id": "r1", "status": "done"},
            "orders": [],
            "summary": {
                "risk": {
                    "status": "active",
                    "notes": ["risk: no equity data, daily_drawdown/max_drawdown skipped"],
                }
            },
        }
    )
    out = capsys.readouterr().out
    assert "risk status=active notes: risk: no equity data" in out
    assert len([line for line in out.splitlines() if line.startswith("risk ")]) == 1


@pytest.mark.asyncio
async def test_scheduled_round_keeps_option_contract_size_and_does_not_requery_orders(
    monkeypatch,
):
    code = "US.AAPL270108C300000"
    cfg = {
        "enabled": True,
        "account_id": "123",
        "trd_env": "SIMULATE",
        "symbols": [code],
        "days": 10,
    }
    api = Mock()
    api.positions.return_value = []
    api.market_snapshot.return_value = [{"code": code, "option_contract_size": 50}]
    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    monkeypatch.setattr(aodink_autopilot, "fetch_daily_bars", Mock(return_value={}))
    monkeypatch.setattr(
        aodink_autopilot, "_load_configs", AsyncMock(return_value=([cfg], []))
    )
    monkeypatch.setattr(
        aodink_autopilot, "_reconcile_open_orders", AsyncMock(return_value=[])
    )
    sync = AsyncMock(
        return_value={"run": {"status": "done"}, "summary": {}, "orders": []}
    )
    monkeypatch.setattr(service, "sync_cycle", sync)
    await aodink_autopilot._run_cycles(
        "owner", place=True, adapter=api, trigger="scheduled"
    )
    assert sync.await_args.kwargs["trigger"] == "scheduled"
    assert sync.await_args.kwargs["snapshots"][0]["option_contract_size"] == 50
    api.orders.assert_not_called()
    api.order_history.assert_not_called()


@pytest.mark.asyncio
async def test_option_round_preserves_exchange_times_through_rotation(monkeypatch):
    code = "US.AAPL270108C300000"
    cfg = {
        "enabled": True,
        "account_id": "123",
        "trd_env": "SIMULATE",
        "symbols": [code, "HK.00700", "US.MSFT"],
        "total_capital": 1000,
        "lot_size": {"US": 1, "HK": 100},
        "order_type": "NORMAL",
        "days": 10,
    }
    received = datetime(2026, 7, 9, 0, 30, tzinfo=UTC)
    clock = Mock()
    clock.now.side_effect = lambda tz: received.astimezone(tz)
    api = Mock()
    api.market_snapshot.return_value = [
        {"code": code, "update_time": "2026-07-08 15:55:00"},
        {"code": "HK.00700", "update_time": "2026-07-08 15:55:00"},
        {"code": "US.MSFT"},
    ]
    bars = Mock(return_value={})
    rotate = AsyncMock(return_value={"items": []})
    db = AsyncMock()
    db.create_run.return_value = {"id": "run"}
    monkeypatch.setattr(aodink_autopilot, "datetime", clock)
    monkeypatch.setattr(aodink_autopilot, "_with_pool", lambda fn: fn())
    monkeypatch.setattr(aodink_autopilot, "fetch_daily_bars", bars)
    monkeypatch.setattr(service, "_db", lambda: db)
    monkeypatch.setattr(service.rotation, "run_rotation", rotate)
    monkeypatch.setattr(
        service.autopilot_risk, "load_risk_config", AsyncMock(return_value=None)
    )

    await aodink_autopilot._run_cycle("owner", place=False, adapter=api, config=cfg)

    snapshots, _, decision = rotate.await_args.args[2:]
    assert [row["as_of"] for row in snapshots] == [
        "2026-07-08T19:55:00+00:00",
        "2026-07-08T07:55:00+00:00",
        received.isoformat(),
    ]
    assert bars.call_args.kwargs["as_of"] == decision == received
    assert decision.isoformat() == "2026-07-08T20:30:00-04:00"

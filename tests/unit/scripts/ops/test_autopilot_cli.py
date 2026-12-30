"""CLI entry point for aodink_autopilot.py: argument parsing."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock, call

import pytest

from scripts.ops import aodink_autopilot
from src.server.services import autopilot as service


def test_parser_parses_each_mode_and_defaults():
    parser = aodink_autopilot.build_parser()
    once = parser.parse_args(["--owner-id", "owner-1", "--once"])
    assert once.owner_id == "owner-1"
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

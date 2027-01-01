"""CLI for rotation compare: argument parsing, price picking and output."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

import pytest

from scripts.ops import rotation_compare
from src.server.services.rotation_review import RotationComparePriceMissing

pytestmark = pytest.mark.enable_socket


def _args(*extra):
    return rotation_compare.build_parser().parse_args(
        [
            "--owner-id",
            "owner-1",
            "--run-id",
            "11111111-1111-1111-1111-111111111111",
            "--end-date",
            "2026-12-31",
            *extra,
        ]
    )


def _run_row(status="done"):
    return {
        "id": "11111111-1111-1111-1111-111111111111",
        "owner_id": "owner-1",
        "created_at": datetime(2026, 12, 30, 2, 0, tzinfo=UTC),
        "config": {"decision_time": "2026-12-30T01:00:00Z"},
        "status": status,
        "items": [
            {"code": "US.TEST", "action": "exit"},
            {"code": "US.AAPL", "action": "enter"},
            {"code": "US.BABA", "action": "watch"},
        ],
    }


def test_parser_parses_holdings_budget_and_defaults():
    args = _args(
        "--start-holdings",
        '{"US.TEST": 100}',
        "--cash-start",
        "500",
        "--budget",
        '{"US.AAPL": 0.5}',
        "--cost-bps",
        "10",
    )
    assert args.start_holdings == {"US.TEST": 100.0}
    assert args.cash_start == 500.0
    assert args.budget == {"US.AAPL": 0.5}
    assert args.cost_bps == 10.0
    assert args.price_source == "futu"
    assert args.start_date is None

    default = _args()
    assert default.start_holdings == {}
    assert default.cash_start == 0.0
    assert default.budget is None
    assert default.cost_bps is None

    numeric = _args("--budget", "250")
    assert numeric.budget == 250.0


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--start-holdings", "{bad"], "not valid JSON"),
        (["--start-holdings", "[1, 2]"], "must be a JSON object"),
        (["--budget", "abc"], "must be a number or a JSON object"),
        (["--budget", "true"], "must be a number or a JSON object"),
        (["--end-date", "31/12/2026"], "invalid date"),
    ],
)
def test_parser_errors_are_clear(extra, message, capsys):
    with pytest.raises(SystemExit) as exc:
        _args(*extra)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_run_uses_first_open_and_end_close_and_prints_comparison(monkeypatch, capsys):
    calls = {}

    def fake_fetch(codes, days, adapter, *, start, end, as_of):
        calls.update(codes=codes, start=start, end=end, as_of=as_of)
        return {
            "US.TEST": [
                {"date": "2026-12-30", "open": 400.0, "close": 999.0},
                {"date": "2026-12-31", "close": 410.0},
            ],
            "US.AAPL": [
                {"time_key": "2026-12-30 00:00:00", "open": 200.0, "close": 999.0},
                {"time_key": "2026-12-31 00:00:00", "close": 220.0},
            ],
        }

    monkeypatch.setattr(rotation_compare, "fetch_daily_bars", fake_fetch)
    args = _args("--start-holdings", '{"US.TEST": 100}', "--cost-bps", "0")
    code = asyncio.run(rotation_compare.run(args, adapter=object(), run_row=_run_row()))
    assert code == 0
    assert calls["as_of"].utcoffset() is not None
    assert calls == {
        "codes": ["US.TEST", "US.AAPL"],
        "start": date(2026, 12, 30),
        "end": date(2026, 12, 31),
        "as_of": calls["as_of"],
    }
    out = capsys.readouterr().out
    # A: sell 100*400=40000, buy 200 AAPL @200 = 40000; end 200*220 = 44000.
    # B: 100 * 410 = 41000.
    assert "A 执行调仓: 期末净值 44000.00" in out
    assert "B 持有不动: 期末净值 41000.00" in out
    assert "毛收益" in out
    assert "差额 (A-B): +3000.00" in out
    assert "负贡献: 否" in out
    assert "sell US.TEST" in out and "buy  US.AAPL" in out


def test_run_uses_futu_fees_by_default_and_flags_negative_contribution(
    monkeypatch, capsys
):
    def fake_fetch(codes, days, adapter, *, start, end, as_of):
        return {
            "US.TEST": [
                {"date": "2026-12-30", "open": 400.0, "close": 999.0},
                {"date": "2026-12-31", "close": 500.0},
            ],
            "US.AAPL": [
                {"date": "2026-12-30", "open": 200.0, "close": 999.0},
                {"date": "2026-12-31", "close": 210.0},
            ],
        }

    monkeypatch.setattr(rotation_compare, "fetch_daily_bars", fake_fetch)
    args = _args("--start-holdings", '{"US.TEST": 100}')
    asyncio.run(rotation_compare.run(args, adapter=object(), run_row=_run_row()))
    out = capsys.readouterr().out
    assert "富途正股费率表" in out
    assert "负贡献: 是" in out
    assert "持有不动" in out


def test_run_raises_when_a_close_is_missing(monkeypatch):
    def fake_fetch(codes, days, adapter, *, start, end, as_of):
        return {
            "US.TEST": [{"date": "2026-12-30", "open": 400.0, "close": 999.0}],
            "US.AAPL": [
                {"date": "2026-12-30", "open": 200.0, "close": 999.0},
                {"date": "2026-12-31", "close": 210.0},
            ],
        }

    monkeypatch.setattr(rotation_compare, "fetch_daily_bars", fake_fetch)
    args = _args("--start-holdings", '{"US.TEST": 100}', "--cost-bps", "0")
    with pytest.raises(RotationComparePriceMissing) as exc:
        asyncio.run(rotation_compare.run(args, adapter=object(), run_row=_run_row()))
    assert exc.value.missing_end == ["US.TEST"]


def test_run_rejects_end_before_start_and_empty_runs():
    row = _run_row()
    row["items"] = []
    with pytest.raises(ValueError, match="no holdings or enter/hold/exit"):
        asyncio.run(rotation_compare.run(_args(), run_row=row))
    with pytest.raises(ValueError, match="after --end-date"):
        asyncio.run(
            rotation_compare.run(
                _args("--start-date", "2027-01-05"),
                run_row=_run_row(),
            )
        )


def test_futu_fee_reads_market_from_code_and_rejects_unknown_markets():
    fee = rotation_compare._futu_fee("HK.00700", "buy", 400.0, 100)
    assert fee > 0
    assert rotation_compare._futu_fee("AAPL.US", "sell", 200.0, 50) > 0
    with pytest.raises(ValueError, match="--cost-bps"):
        rotation_compare._futu_fee("600519.SH", "buy", 100.0, 100)


def test_main_reports_errors_without_traceback(monkeypatch, capsys):
    def fail(*_a, **_k):
        raise ValueError("boom")

    monkeypatch.setattr(rotation_compare, "run", fail)
    code = rotation_compare.main(
        [
            "--owner-id",
            "o",
            "--run-id",
            "r",
            "--end-date",
            "2026-12-31",
            "--dsn",
            "postgresql://u:p@localhost/db",
        ]
    )
    assert code == 1
    assert "error: boom" in capsys.readouterr().err


def test_missing_decision_does_not_substitute_creation_date():
    row = _run_row()
    row.pop("config")
    with pytest.raises(ValueError, match="decision time"):
        asyncio.run(rotation_compare.run(_args(), adapter=object(), run_row=row))

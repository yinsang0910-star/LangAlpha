"""Real market-data provider wiring: Futu bars/snapshots mapped for rotation.

No OpenD: a fake adapter implements ``history_kline`` and ``market_snapshot``
and the history cache is pointed at ``tmp_path``.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from mcp_servers.futu_opend.adapter import FutuAdapterError
from scripts.ops import aodink_market as market


class FakeAdapter:
    def __init__(
        self, rows: dict[str, list[dict]], snapshots: list[dict] | None = None
    ):
        self.rows = rows
        self.snapshots = snapshots or []
        self.calls: list[tuple] = []

    def history_kline(self, code, start, end, ktype="K_DAY", autype="QFQ"):
        self.calls.append(("history_kline", code, start, end, ktype, autype))
        return [
            row
            for row in self.rows.get(code, [])
            if start <= row["time_key"][:10] <= end
        ]

    def market_snapshot(self, codes):
        self.calls.append(("market_snapshot", tuple(codes)))
        return list(self.snapshots)


def _row(code: str, day: date, close: float) -> dict:
    return {
        "code": code,
        "time_key": f"{day.isoformat()} 00:00:00",
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "volume": 1000,
        "turnover": 1_000_000.0,
    }


def test_fetch_daily_bars_maps_fields_sorts_and_drops_unclosed_day(
    tmp_path, monkeypatch
):
    today = date(2026, 1, 9)
    days = [today - timedelta(days=n) for n in (4, 3, 2, 1, 0)]
    code = "HK.00700"
    rows = {
        code: [_row(code, d, 100.0 + i) for i, d in enumerate(days)]
        + [_row(code, today + timedelta(days=1), 999.0)]
    }
    adapter = FakeAdapter(rows)

    from datetime import UTC, datetime

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 1, 9, 7, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(market.history_store, "datetime", Clock)
    bars = market.fetch_daily_bars(
        [code.lower()],
        None,
        adapter,
        start=days[0],
        end=days[-1],
        as_of=Clock.now(UTC),
        history_root=tmp_path,
    )

    assert list(bars) == [code]
    result = bars[code]
    # Today's bar (as_of day) and the future bar are excluded; strictly earlier days stay.
    assert [b["date"] for b in result] == [d.isoformat() for d in days[:-1]]
    first = result[0]
    assert first == {
        "code": code,
        "time_key": f"{days[0].isoformat()} 00:00:00",
        "date": days[0].isoformat(),
        "open": 99.0,
        "high": 101.0,
        "low": 98.0,
        "close": 100.0,
        "volume": 1000.0,
        "turnover": 1_000_000.0,
        "ktype": "K_DAY",
        "autype": "QFQ",
        "adjustment_version": "2026-01-09",
    }
    call = adapter.calls[0]
    assert call[0] == "history_kline"
    assert call[4:] == ("K_DAY", "qfq")


def test_fetch_daily_bars_uses_history_cache_and_explicit_range(tmp_path):
    start, end = date(2026, 1, 5), date(2026, 1, 6)
    code = "US.AAPL"
    adapter = FakeAdapter({code: [_row(code, start, 200.0), _row(code, end, 201.0)]})

    first = market.fetch_daily_bars(
        [code], None, adapter, start=start, end=end, history_root=tmp_path
    )
    calls_after_first = len(adapter.calls)
    second = market.fetch_daily_bars(
        [code], None, adapter, start=start, end=end, history_root=tmp_path
    )

    assert [b["date"] for b in first[code]] == [start.isoformat(), end.isoformat()]
    assert second == first
    assert len(adapter.calls) == calls_after_first == 1


def test_fetch_daily_bars_rejects_bad_arguments(tmp_path):
    with pytest.raises(ValueError, match="codes"):
        market.fetch_daily_bars([], 10, FakeAdapter({}), history_root=tmp_path)
    with pytest.raises(ValueError, match="days"):
        market.fetch_daily_bars(["HK.00700"], 0, FakeAdapter({}), history_root=tmp_path)
    with pytest.raises(ValueError, match="start and end"):
        market.fetch_daily_bars(
            ["HK.00700"],
            None,
            FakeAdapter({}),
            start="2026-01-01",
            history_root=tmp_path,
        )
    with pytest.raises(ValueError, match="after"):
        market.fetch_daily_bars(
            ["HK.00700"],
            None,
            FakeAdapter({}),
            start="2026-01-02",
            end="2026-01-01",
            history_root=tmp_path,
        )


def test_fetch_snapshots_maps_code_price_turnover_and_market():
    adapter = FakeAdapter(
        {},
        snapshots=[
            {
                "code": "hk.00700",
                "last_price": 380.2,
                "bid_price": "380.0",
                "ask_price": 380.4,
                "turnover": "1234567.5",
                "volume": 100,
            },
            {"code": "US.AAPL", "last_price": None, "turnover": 2_000_000_000.0},
            {"last_price": 1.0, "turnover": 1.0},
        ],
    )

    snapshots = market.fetch_snapshots(["hk.00700", "US.AAPL"], adapter)

    for snapshot, currency in zip(snapshots, ["HKD", "USD"], strict=True):
        assert snapshot.pop("currency") == currency
        assert snapshot.pop("as_of").endswith("+00:00")
        assert not snapshot.pop("suspension")
        assert snapshot.pop("lot_size") is None
    assert snapshots == [
        {
            "code": "HK.00700",
            "last_price": 380.2,
            "bid_price": 380.0,
            "ask_price": 380.4,
            "turnover": 1234567.5,
            "market": "HK",
        },
        {
            "code": "US.AAPL",
            "last_price": None,
            "bid_price": None,
            "ask_price": None,
            "turnover": 2_000_000_000.0,
            "market": "US",
        },
    ]
    assert adapter.calls == [("market_snapshot", ("HK.00700", "US.AAPL"))]


def test_fetch_snapshots_rejects_empty_codes_and_propagates_adapter_errors():
    with pytest.raises(ValueError, match="codes"):
        market.fetch_snapshots([], FakeAdapter({}))

    class Broken:
        def market_snapshot(self, codes):
            raise FutuAdapterError("connection", "OpenD unavailable")

    with pytest.raises(FutuAdapterError, match="OpenD unavailable"):
        market.fetch_snapshots(["HK.00700"], Broken())

"""Unit tests for the futu_opend local history cache (no live OpenD)."""

from __future__ import annotations

import os
from datetime import date, timedelta

import pytest

from mcp_servers.futu_opend import history_store
from mcp_servers.futu_opend.adapter import FutuAdapterError
from tests.unit.mcp_servers.test_futu_opend import FakeDF, client, make_fake_futu


def _d(days_ago: int) -> str:
    return (date(2026, 2, 14) - timedelta(days=days_ago)).isoformat()


def _bars(code: str, *days: str) -> list[dict]:
    return [
        {"code": code, "time_key": f"{d} 00:00:00", "open": 1.0, "close": 1.0}
        for d in days
    ]


def test_load_bars_caches_dedupes_and_never_refetches(tmp_path):
    day1, day2 = "2026-01-05", "2026-01-06"
    calls: list[dict] = []

    def request(kwargs):
        calls.append(kwargs)
        return 0, FakeDF(_bars("HK.00700", day1, day2, day2)), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    first = history_store.load_bars("HK.00700", day1, day2, client=api, root=tmp_path)
    assert [r["time_key"] for r in first] == [
        f"{day1} 00:00:00",
        f"{day2} 00:00:00",
    ]
    assert len(calls) == 1
    second = history_store.load_bars("HK.00700", day1, day2, client=api, root=tmp_path)
    assert second == first
    assert len(calls) == 1
    assert len(list(tmp_path.glob("HK.00700_K_DAY_qfq_*.jsonl"))) == 1
    assert not list(tmp_path.glob("*.coverage.json"))
    assert not list(tmp_path.glob("*.tmp"))


def test_load_bars_fetches_only_uncovered_gaps(tmp_path):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF(_bars("US.AAPL", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    history_store.load_bars(
        "US.AAPL", "2026-01-06", "2026-01-06", client=api, root=tmp_path
    )
    rows = history_store.load_bars(
        "US.AAPL", "2026-01-05", "2026-01-07", client=api, root=tmp_path
    )
    assert calls == [(d, d) for d in ["2026-01-06", "2026-01-05", "2026-01-07"]]
    assert [x["time_key"][:10] for x in rows] == [
        "2026-01-05",
        "2026-01-06",
        "2026-01-07",
    ]


def test_load_bars_rebuilds_damaged_cache(tmp_path):
    stale = tmp_path / "HK.00700_K_DAY_qfq.coverage.json"
    stale.write_text('["not", "valid"', encoding="utf-8")
    bars = tmp_path / "HK.00700_K_DAY_qfq.jsonl"
    bars.write_text("{broken json\n", encoding="utf-8")
    calls: list[dict] = []

    def request(kwargs):
        calls.append(kwargs)
        return 0, FakeDF(_bars("HK.00700", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    rows = history_store.load_bars(
        "HK.00700", _d(40), _d(38), client=api, root=tmp_path
    )
    assert len(rows) == 1
    assert len(calls) == 1
    current = next(tmp_path.glob("*qfq_*.jsonl"))
    current.write_text("{broken", encoding="utf-8")
    assert (
        history_store.load_bars("HK.00700", _d(40), _d(38), client=api, root=tmp_path)
        == rows
    )
    assert len(calls) == 2
    assert current.read_text(encoding="utf8").count("\n") == 1


def test_load_bars_does_not_cover_today_future_or_empty_results(tmp_path, monkeypatch):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF(_bars("US.AAPL", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    from datetime import UTC, datetime

    class Clock(datetime):
        instant = datetime(2026, 12, 30, 17, tzinfo=UTC)

        @classmethod
        def now(cls, tz):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(history_store, "datetime", Clock)
    today = "2026-12-30"
    assert not history_store.load_bars(
        "US.AAPL", today, "2026-12-31", client=api, root=tmp_path
    )
    assert not calls
    Clock.instant = datetime(2026, 12, 30, 21, tzinfo=UTC)
    for _ in range(2):
        assert history_store.load_bars(
            "US.AAPL", today, today, client=api, root=tmp_path
        )
    assert calls == [(today, today)]
    Clock.instant = datetime(2026, 12, 31, 16, tzinfo=UTC)
    changed = history_store.load_bars(
        "US.AAPL", today, today, client=api, root=tmp_path
    )
    assert changed[0]["adjustment_version"] == "2026-12-31"
    assert len(calls) == 2


def test_load_bars_does_not_cover_empty_answers(tmp_path):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF([]), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    history_store.load_bars("HK.00700", _d(40), _d(35), client=api, root=tmp_path)
    history_store.load_bars("HK.00700", _d(40), _d(35), client=api, root=tmp_path)
    assert len(calls) == 2


def test_load_bars_surfaces_classified_errors_and_bad_dates(tmp_path):
    fake, _, _ = make_fake_futu({"request_history_kline": (-1, "历史K线额度已用完")})
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        history_store.load_bars("HK.00700", _d(40), _d(35), client=api, root=tmp_path)
    assert err.value.code == "quota_exhausted"
    with pytest.raises(FutuAdapterError) as err:
        history_store.load_bars("HK.00700", _d(35), _d(40), client=api, root=tmp_path)
    assert err.value.code == "invalid_argument"
    assert not (tmp_path / "HK.00700_K_DAY_qfq.jsonl").exists()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"code": r"..\..\x"},
        {"code": r"HK.00700\..\.."},
        {"code": "HK.00700/../../x"},
        {"code": "HK.00700", "ktype": r"..\..\K_DAY"},
        {"code": "HK.00700", "autype": "../QFQ"},
        {"code": ".."},
        {"code": ""},
        {"code": "HK 00700"},
    ],
)
def test_load_bars_rejects_unsafe_cache_names(tmp_path, kwargs):
    fake, _, _ = make_fake_futu()
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        history_store.load_bars(
            kwargs.get("code", "HK.00700"),
            _d(40),
            _d(35),
            ktype=kwargs.get("ktype", "K_DAY"),
            autype=kwargs.get("autype", "QFQ"),
            client=api,
            root=tmp_path,
        )
    assert err.value.code == "invalid_argument"
    assert list(tmp_path.iterdir()) == []
    assert not (tmp_path.parent / "x.jsonl").exists()


def test_load_bars_normalizes_case_into_one_cache_entry(tmp_path):
    calls: list[dict] = []

    def request(kwargs):
        calls.append(kwargs)
        return 0, FakeDF(_bars("HK.00700", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    upper = history_store.load_bars(
        "HK.00700",
        "2026-01-05",
        "2026-01-05",
        "K_DAY",
        "QFQ",
        client=api,
        root=tmp_path,
    )
    lower = history_store.load_bars(
        "hk.00700",
        "2026-01-05",
        "2026-01-05",
        "k_day",
        "qfq",
        client=api,
        root=tmp_path,
    )
    assert upper == lower
    assert len(calls) == 1
    assert len(list(tmp_path.glob("*.jsonl"))) == 1


def test_load_bars_evicts_oldest_series_over_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("FUTU_HISTORY_MAX_BYTES", raising=False)

    def request(kwargs):
        return 0, FakeDF(_bars(kwargs["code"], kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    history_store.load_bars("HK.00700", _d(40), _d(38), client=api, root=tmp_path)
    for path in tmp_path.iterdir():
        os.utime(path, (1_000_000, 1_000_000))
    history_store.load_bars("US.AAPL", _d(40), _d(38), client=api, root=tmp_path)
    monkeypatch.setenv("FUTU_HISTORY_MAX_BYTES", "1")
    history_store.load_bars("US.TSLA", _d(40), _d(38), client=api, root=tmp_path)
    names = sorted(p.name for p in tmp_path.glob("*.jsonl"))
    assert all(name.startswith("US.TSLA_") for name in names)
    assert len(names) == 1


def test_quota_status_reports_used_and_remain():
    fake, _, _ = make_fake_futu({"get_history_kl_quota": (0, (232, 68, []))})
    api, _ = client(fake)
    assert history_store.quota_status(client=api) == {
        "used": 232,
        "remain": 68,
        "detail": [],
    }


def test_regression_partial_coverage_retries_unreturned_session(tmp_path):
    calls = []

    def request(kwargs):
        calls.append(kwargs["start"])
        return 0, FakeDF(_bars("US.AAPL", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    for _ in range(2):
        history_store.load_bars(
            "US.AAPL", "2026-01-05", "2026-01-06", client=api, root=tmp_path
        )
    assert calls == ["2026-01-05", "2026-01-06"]


def test_concurrent_disjoint_writes_are_merged(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start_together = Barrier(2)

    class Feed:
        calls = []

        def history_kline(self, code, start, end, **kwargs):
            self.calls.append(start)
            return _bars(code, start)

    api = Feed()

    def fetch(day):
        start_together.wait()
        return history_store.load_bars("HK.00700", day, day, client=api, root=tmp_path)

    days = ["2026-01-05", "2026-01-06"]
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert all(executor.map(fetch, days))
    rows = history_store.load_bars("HK.00700", *days, client=api, root=tmp_path)
    assert [row["time_key"][:10] for row in rows] == days
    assert sorted(api.calls) == days

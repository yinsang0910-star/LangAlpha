"""Unit tests for the futu_opend local history cache (no live OpenD)."""

from __future__ import annotations

import os
from datetime import date, timedelta

import pytest

from mcp_servers.futu_opend import history_store
from mcp_servers.futu_opend.adapter import FutuAdapterError
from tests.unit.mcp_servers.test_futu_opend import FakeDF, client, make_fake_futu


def _d(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def _bars(code: str, *days: str) -> list[dict]:
    return [{"code": code, "time_key": f"{d} 00:00:00", "close": 1.0} for d in days]


def test_load_bars_caches_dedupes_and_never_refetches(tmp_path):
    day1, day2 = _d(40), _d(39)
    calls: list[dict] = []

    def request(kwargs):
        calls.append(kwargs)
        return 0, FakeDF(_bars("HK.00700", day1, day2, day2)), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    first = history_store.load_bars(
        "HK.00700", _d(40), _d(35), client=api, root=tmp_path
    )
    assert [r["time_key"] for r in first] == [
        f"{day1} 00:00:00",
        f"{day2} 00:00:00",
    ]
    assert len(calls) == 1
    second = history_store.load_bars(
        "HK.00700", _d(40), _d(35), client=api, root=tmp_path
    )
    assert second == first
    assert len(calls) == 1
    assert (tmp_path / "HK.00700_K_DAY_QFQ.jsonl").exists()
    assert (tmp_path / "HK.00700_K_DAY_QFQ.coverage.json").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_load_bars_fetches_only_uncovered_gaps(tmp_path):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF(_bars("US.AAPL", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    history_store.load_bars("US.AAPL", _d(40), _d(36), client=api, root=tmp_path)
    assert calls == [(_d(40), _d(36))]
    rows = history_store.load_bars("US.AAPL", _d(43), _d(33), client=api, root=tmp_path)
    assert calls[1:] == [(_d(43), _d(41)), (_d(35), _d(33))]
    assert [r["time_key"][:10] for r in rows] == [_d(43), _d(40), _d(35)]


def test_load_bars_rebuilds_damaged_cache(tmp_path):
    stale = tmp_path / "HK.00700_K_DAY_QFQ.coverage.json"
    stale.write_text('["not", "valid"', encoding="utf-8")
    bars = tmp_path / "HK.00700_K_DAY_QFQ.jsonl"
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
    assert bars.read_text(encoding="utf-8").startswith("{")
    assert bars.read_text(encoding="utf-8").count("\n") == 1
    assert stale.read_text(encoding="utf-8").startswith("[[")


def test_load_bars_does_not_cover_today_future_or_empty_results(tmp_path):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF(_bars("HK.00700", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    today = date.today().isoformat()
    history_store.load_bars("HK.00700", today, today, client=api, root=tmp_path)
    history_store.load_bars("HK.00700", today, today, client=api, root=tmp_path)
    future = (date.today() + timedelta(days=3)).isoformat()
    history_store.load_bars("HK.00700", future, future, client=api, root=tmp_path)
    history_store.load_bars("HK.00700", future, future, client=api, root=tmp_path)
    assert calls == [(today, today), (today, today), (future, future), (future, future)]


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
    assert not (tmp_path / "HK.00700_K_DAY_QFQ.jsonl").exists()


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
        "HK.00700", _d(40), _d(38), "K_DAY", "QFQ", client=api, root=tmp_path
    )
    lower = history_store.load_bars(
        "hk.00700", _d(40), _d(38), "k_day", "qfq", client=api, root=tmp_path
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
    names = sorted(p.name for p in tmp_path.iterdir())
    assert all(name.startswith("US.TSLA_") for name in names)
    assert len(names) == 2


def test_quota_status_reports_used_and_remain():
    fake, _, _ = make_fake_futu({"get_history_kl_quota": (0, (232, 68, []))})
    api, _ = client(fake)
    assert history_store.quota_status(client=api) == {
        "used": 232,
        "remain": 68,
        "detail": [],
    }

"""Unit tests for the futu_opend local history cache (no live OpenD)."""

from __future__ import annotations

import pytest

from mcp_servers.futu_opend import history_store
from mcp_servers.futu_opend.adapter import FutuAdapterError
from tests.unit.mcp_servers.test_futu_opend import FakeDF, client, make_fake_futu


def _bars(code: str, *keys: str) -> list[dict]:
    return [{"code": code, "time_key": f"{k} 00:00:00", "close": 1.0} for k in keys]


def test_load_bars_caches_dedupes_and_never_refetches(tmp_path):
    calls: list[dict] = []

    def request(kwargs):
        calls.append(kwargs)
        return (
            0,
            FakeDF(_bars("HK.00700", "2026-12-01", "2026-12-02", "2026-12-02")),
            None,
        )

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    first = history_store.load_bars(
        "HK.00700", "2026-12-01", "2026-12-05", client=api, root=tmp_path
    )
    assert [r["time_key"] for r in first] == [
        "2026-12-01 00:00:00",
        "2026-12-02 00:00:00",
    ]
    assert len(calls) == 1
    second = history_store.load_bars(
        "HK.00700", "2026-12-01", "2026-12-05", client=api, root=tmp_path
    )
    assert second == first
    assert len(calls) == 1
    assert (tmp_path / "HK.00700_K_DAY_QFQ.jsonl").exists()
    assert (tmp_path / "HK.00700_K_DAY_QFQ.coverage.json").exists()


def test_load_bars_fetches_only_uncovered_gaps(tmp_path):
    calls: list[tuple[str, str]] = []

    def request(kwargs):
        calls.append((kwargs["start"], kwargs["end"]))
        return 0, FakeDF(_bars("US.AAPL", kwargs["start"])), None

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    history_store.load_bars(
        "US.AAPL", "2026-12-01", "2026-12-05", client=api, root=tmp_path
    )
    assert calls == [("2026-12-01", "2026-12-05")]
    rows = history_store.load_bars(
        "US.AAPL", "2026-11-28", "2026-12-10", client=api, root=tmp_path
    )
    assert calls[1:] == [("2026-11-28", "2026-11-30"), ("2026-12-06", "2026-12-10")]
    assert [r["time_key"][:10] for r in rows] == [
        "2026-11-28",
        "2026-12-01",
        "2026-12-06",
    ]


def test_load_bars_surfaces_classified_errors_and_bad_dates(tmp_path):
    fake, _, _ = make_fake_futu({"request_history_kline": (-1, "历史K线额度已用完")})
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        history_store.load_bars(
            "HK.00700", "2026-12-01", "2026-12-05", client=api, root=tmp_path
        )
    assert err.value.code == "quota_exhausted"
    with pytest.raises(FutuAdapterError) as err:
        history_store.load_bars(
            "HK.00700", "2026-12-05", "2026-12-01", client=api, root=tmp_path
        )
    assert err.value.code == "invalid_argument"
    assert not (tmp_path / "HK.00700_K_DAY_QFQ.jsonl").exists()


def test_quota_status_reports_used_and_remain():
    fake, _, _ = make_fake_futu({"get_history_kl_quota": (0, (232, 68, []))})
    api, _ = client(fake)
    assert history_store.quota_status(client=api) == {
        "used": 232,
        "remain": 68,
        "detail": [],
    }

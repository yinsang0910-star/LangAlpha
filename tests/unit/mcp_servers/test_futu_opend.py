"""Unit tests for the Futu OpenD adapter and its MCP surface (no live OpenD)."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_servers.futu_opend.adapter import (
    FutuAdapterError,
    FutuOpenD,
    OpenDConfig,
    classify_error,
    round_price,
    tick_size,
)
from mcp_servers.futu_opend.server import futu_list_accounts, futu_place_order


class FakeDF:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.empty = not rows

    def to_dict(self, orient: str = "records") -> list[dict[str, Any]]:
        assert orient == "records"
        return [dict(r) for r in self._rows]


def make_fake_futu(responses: dict[str, Any] | None = None):
    """Build a fake ``futu`` module that records every call.

    ``responses`` maps a method name to a ``(ret, data)`` tuple or a callable
    taking the method kwargs.
    """
    responses = dict(responses or {})
    responses.setdefault(
        "get_acc_list",
        (
            0,
            FakeDF(
                [
                    {"acc_id": 1, "trd_env": "SIMULATE"},
                    {"acc_id": 90000001, "trd_env": "SIMULATE"},
                    {"acc_id": 7, "trd_env": "REAL"},
                ]
            ),
        ),
    )
    calls: list[tuple[str, str, dict[str, Any]]] = []
    closed: list[str] = []

    class FakeTrade:
        def __init__(self, filter_trdmarket="HK", host="127.0.0.1", port=11111, **kw):
            self.market = filter_trdmarket
            self.init = {
                "filter_trdmarket": filter_trdmarket,
                "host": host,
                "port": port,
            }
            calls.append(("init", "trade", self.init))

        def close(self):
            closed.append("trade")

        def __getattr__(self, name: str):
            def method(**kwargs):
                calls.append((name, "trade", kwargs))
                answer = responses.get(name, (0, FakeDF([])))
                return answer(kwargs) if callable(answer) else answer

            return method

    class FakeQuote:
        def __init__(self, host="127.0.0.1", port=11111, **kw):
            calls.append(("init", "quote", {"host": host, "port": port}))

        def close(self):
            closed.append("quote")

        def __getattr__(self, name: str):
            def method(*args, **kwargs):
                calls.append((name, "quote", {"args": args, **kwargs}))
                answer = responses.get(name, (0, FakeDF([])))
                if callable(answer):
                    return answer({"args": args, **kwargs})
                return answer

            return method

    module = SimpleNamespace(OpenSecTradeContext=FakeTrade, OpenQuoteContext=FakeQuote)
    return module, calls, closed


def client(fake, **config):
    kwargs = {"timeout_seconds": 1.0, "login_retries": 2, "login_backoff_base": 0.0}
    kwargs.update(config)
    sleeps: list[float] = []
    return (
        FutuOpenD(
            OpenDConfig(**kwargs),
            futu_module=fake,
            sleep=sleeps.append,
        ),
        sleeps,
    )


# --- price ticks -----------------------------------------------------------


def test_us_price_rounds_to_cent():
    assert round_price("US", 12.345) == 12.35
    assert round_price("US", 0.004) == 0.0


@pytest.mark.parametrize(
    ("price", "tick"),
    [
        (0.1, 0.001),
        (0.25, 0.001),
        (2.5, 0.005),
        (10.0, 0.005),
        (20, 0.01),
        (24.12, 0.02),
        (55.0, 0.05),
        (150.0, 0.1),
        (300.0, 0.2),
        (700.0, 0.5),
        (1500.0, 1.0),
        (3000.0, 2.0),
        (6000.0, 5.0),
    ],
)
def test_hk_tick_table(price, tick):
    assert float(tick_size("HK", price)) == tick


def test_hk_rounding_uses_the_band_tick():
    assert round_price("HK", 12.345) == 12.35  # 0.01 band
    assert round_price("HK", 150.04) == 150.0  # 0.1 band
    assert round_price("HK", 0.1234) == 0.123  # 0.001 band


def test_unknown_market_price_passes_through():
    assert round_price("SG", 1.234567) == 1.234567
    assert tick_size("SG", 1.0) is None


# --- accounts / reads ------------------------------------------------------


def test_list_accounts_uses_all_market_context_and_drops_sensitive_fields():
    fake, calls, closed = make_fake_futu(
        {
            "get_acc_list": (
                0,
                FakeDF(
                    [
                        {
                            "acc_id": 90000001,
                            "trd_env": "SIMULATE",
                            "acc_type": "MARGIN",
                            "sim_acc_type": "STOCK_AND_OPTION",
                            "security_firm": "N/A",
                            "trdmarket_auth": ["US"],
                            "acc_status": "ACTIVE",
                            "acc_role": "N/A",
                            "card_num": "secret",
                            "uni_card_num": "secret",
                        }
                    ]
                ),
            )
        }
    )
    api, _ = client(fake)
    rows = api.list_accounts()
    assert rows == [
        {
            "acc_id": 90000001,
            "trd_env": "SIMULATE",
            "acc_type": "MARGIN",
            "sim_acc_type": "STOCK_AND_OPTION",
            "security_firm": "N/A",
            "trdmarket_auth": ["US"],
            "acc_status": "ACTIVE",
            "acc_role": "N/A",
        }
    ]
    assert calls[0][2]["filter_trdmarket"] == "N/A"
    assert closed == ["trade"]


def test_account_info_forwards_filters_and_sanitizes_nan():
    fake, calls, _ = make_fake_futu(
        {
            "accinfo_query": (
                0,
                FakeDF([{"total_assets": 783330.9, "risk_level": float("nan")}]),
            )
        }
    )
    api, _ = client(fake)
    row = api.account_info(90000001, "SIMULATE", "US", currency="USD")
    assert row == {"total_assets": 783330.9, "risk_level": None}
    call = [c for c in calls if c[0] == "accinfo_query"][0]
    assert call[2] == {
        "trd_env": "SIMULATE",
        "acc_id": 90000001,
        "refresh_cache": False,
        "currency": "USD",
    }


def test_positions_orders_and_deals_pass_account_and_env_verbatim():
    fake, calls, _ = make_fake_futu(
        {
            "position_list_query": (0, FakeDF([{"code": "HK.00700", "qty": 100.0}])),
            "order_list_query": (0, FakeDF([{"order_id": "1"}])),
            "deal_list_query": (-1, "模拟交易不支持成交数据"),
        }
    )
    api, _ = client(fake)
    assert (
        api.positions(42, "SIMULATE", "HK", refresh_cache=True)[0]["code"] == "HK.00700"
    )
    assert (
        api.orders(42, "REAL", "US", status_filter_list=["SUBMITTED"])[0]["order_id"]
        == "1"
    )
    with pytest.raises(FutuAdapterError) as err:
        api.deals(42, "SIMULATE", "HK")
    assert err.value.code == "unsupported"
    assert err.value.retryable is False
    by_method = {c[0]: c[2] for c in calls if c[0] != "init"}
    assert by_method["position_list_query"]["trd_env"] == "SIMULATE"
    assert by_method["order_list_query"]["trd_env"] == "REAL"
    assert by_method["order_list_query"]["status_filter_list"] == ["SUBMITTED"]
    assert by_method["deal_list_query"]["trd_env"] == "SIMULATE"


def test_order_and_deal_history_require_dates_and_pass_market():
    fake, calls, _ = make_fake_futu()
    api, _ = client(fake)
    api.order_history(7, "SIMULATE", "US", start="2026-01-01", end="2026-12-29")
    api.deal_history(7, "SIMULATE", "US", start="2026-01-01", end="2026-12-29")
    with pytest.raises(FutuAdapterError) as err:
        api.order_history(7, "SIMULATE", "US", start="", end="2026-12-29")
    assert err.value.code == "invalid_argument"
    history = [c for c in calls if c[0] == "history_order_list_query"][0]
    assert history[2]["start"] == "2026-01-01"
    assert any(c[0] == "history_deal_list_query" for c in calls)


def test_market_snapshot_passes_codes_to_quote_context():
    fake, calls, closed = make_fake_futu(
        {
            "get_market_snapshot": (
                0,
                FakeDF([{"code": "US.AAPL", "last_price": 343.88}]),
            )
        }
    )
    api, _ = client(fake)
    rows = api.market_snapshot(["US.AAPL", "HK.00700"])
    assert rows[0]["last_price"] == 343.88
    snap = [c for c in calls if c[0] == "get_market_snapshot"][0]
    assert snap[1] == "quote"
    assert snap[2]["args"] == (["US.AAPL", "HK.00700"],)
    assert closed == ["quote"]
    with pytest.raises(FutuAdapterError) as err:
        api.market_snapshot([])
    assert err.value.code == "invalid_argument"


# --- errors / timeouts / login backoff -------------------------------------


@pytest.mark.parametrize(
    ("message", "code", "retryable"),
    [
        ("ERROR. Nonexisting acc_id 90000002!", "not_found", False),
        ("未知股票 NOPE_INVALID", "not_found", False),
        ("模拟交易不支持成交数据", "unsupported", False),
        ("Abnormal event timeout", "timeout", True),
        ("Connection lost", "connection", True),
        ("Context status bad", "connection", True),
        ("login required", "login_required", True),
        ("ERROR. Parameter error", "invalid_argument", False),
        (
            "单次查询的时间跨度不能超过 360 天，如需查询更早记录请分段查询",
            "invalid_argument",
            False,
        ),
        ("order rejected by broker", "rejected", False),
        ("something odd", "source_error", False),
    ],
)
def test_classify_error(message, code, retryable):
    err = classify_error(message, ret_code=-1)
    assert (err.code, err.retryable) == (code, retryable)


def test_login_required_on_read_backs_off_then_succeeds():
    answers = [(-1, "login required"), (0, FakeDF([{"acc_id": 1}]))]

    def get_acc_list(_kwargs):
        return answers.pop(0)

    fake, _, _ = make_fake_futu({"get_acc_list": get_acc_list})
    api, sleeps = client(fake, login_backoff_base=0.25)
    assert api.list_accounts() == [{"acc_id": 1}]
    assert sleeps == [0.25]


def test_login_required_on_read_exhausted_returns_retryable_error_with_delay():
    fake, calls, closed = make_fake_futu({"get_acc_list": (-1, "login required")})
    api, sleeps = client(fake, login_retries=2, login_backoff_base=0.5)
    with pytest.raises(FutuAdapterError) as err:
        api.list_accounts()
    assert err.value.code == "login_required"
    assert err.value.retryable is True
    assert err.value.retry_after_seconds == 2.0
    assert sleeps == [0.5, 1.0]
    assert closed == ["trade"] * 3  # every attempt closes its context


def test_mutation_does_not_retry_login_required():
    fake, _, _ = make_fake_futu({"place_order": (-1, "login required")})
    api, sleeps = client(fake, login_retries=3)
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            1, "SIMULATE", "US", code="US.AAPL", trd_side="BUY", qty=1, price=1
        )
    assert err.value.code == "login_required"
    assert err.value.retryable is False
    assert sleeps == []


def test_write_timeout_is_outcome_unknown_and_never_retried():
    import time as _time

    fake, calls, _ = make_fake_futu(
        {"place_order": lambda _k: (_time.sleep(0.2), (0, FakeDF([])))[1]}
    )
    api, sleeps = client(fake, timeout_seconds=0.03, login_retries=3)
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            90000001, "SIMULATE", "US", code="US.AAPL", trd_side="BUY", qty=1, price=1
        )
    assert (err.value.code, err.value.retryable) == ("outcome_unknown", False)
    assert err.value.requested_at <= err.value.as_dict()["returned_at"]
    assert sleeps == []
    assert [c[0] for c in calls].count("place_order") == 1
    assert [c[0] for c in calls].count("init") == 1


def test_write_connection_error_is_outcome_unknown_not_retryable():
    fake, calls, _ = make_fake_futu({"modify_order": (-1, "Connection lost")})
    api, sleeps = client(fake, login_retries=3)
    with pytest.raises(FutuAdapterError) as err:
        api.modify_order(90000001, "SIMULATE", "US", order_id="1", qty=1, price=10)
    assert (err.value.code, err.value.retryable) == ("outcome_unknown", False)
    assert sleeps == []
    assert [c[0] for c in calls].count("modify_order") == 1


def test_cancel_timeout_is_outcome_unknown_not_retryable():
    fake, calls, _ = make_fake_futu({"modify_order": (-1, "Abnormal event timeout")})
    api, sleeps = client(fake, login_retries=3)
    with pytest.raises(FutuAdapterError) as err:
        api.cancel_order(90000001, "SIMULATE", "US", order_id="1", idempotency_key="k")
    assert (err.value.code, err.value.retryable) == ("outcome_unknown", False)
    assert sleeps == []
    assert [c[0] for c in calls].count("modify_order") == 1


def test_quote_login_required_backoff_sets_retry_after():
    fake, _, _ = make_fake_futu({"get_market_snapshot": (-1, "login required")})
    api, sleeps = client(fake, login_retries=2, login_backoff_base=0.5)
    with pytest.raises(FutuAdapterError) as err:
        api.market_snapshot(["US.AAPL"])
    assert err.value.code == "login_required"
    assert err.value.retry_after_seconds == 2.0
    assert sleeps == [0.5, 1.0]


def test_bounded_call_times_out_without_leaking_raw_exception():
    import time as _time

    fake, _, _ = make_fake_futu(
        {"get_acc_list": lambda _k: (_time.sleep(0.3), (0, FakeDF([])))[1]}
    )
    api, _ = client(fake, timeout_seconds=0.05)
    with pytest.raises(FutuAdapterError) as err:
        api.list_accounts()
    assert err.value.code == "timeout"
    assert err.value.retryable is True


def test_unexpected_sdk_exception_is_classified():
    def boom(_args):
        raise RuntimeError("Connection lost")

    fake, _, _ = make_fake_futu({"get_market_snapshot": boom})
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        api.market_snapshot(["US.AAPL"])
    assert err.value.code == "connection"
    assert err.value.retryable is True


def test_missing_sdk_is_reported_as_sdk_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "futu", None)
    api = FutuOpenD(OpenDConfig(timeout_seconds=1))
    with pytest.raises(FutuAdapterError) as err:
        api.list_accounts()
    assert err.value.code == "sdk_missing"
    assert err.value.retryable is False


# --- orders ---------------------------------------------------------------


def test_place_order_rounds_price_passes_env_and_forwards_idempotency_key():
    fake, calls, _ = make_fake_futu(
        {"place_order": (0, FakeDF([{"order_id": "9001"}]))}
    )
    api, _ = client(fake)
    result = api.place_order(
        90000001,
        "SIMULATE",
        "US",
        code="US.AAPL",
        trd_side="BUY",
        qty=1,
        price=100.128,
        idempotency_key="key-123",
    )
    assert result["orders"] == [{"order_id": "9001"}]
    assert result["requested_at"] <= result["returned_at"]
    assert result["price"] == 100.13
    assert result["requested_price"] == 100.128
    assert result["idempotency_key"] == "key-123"
    call = [c for c in calls if c[0] == "place_order"][0][2]
    assert call["trd_env"] == "SIMULATE"
    assert call["price"] == 100.13
    assert call["remark"] == "key-123"
    assert call["acc_id"] == 90000001


def test_place_order_real_requires_explicit_deployment_override():
    fake, calls, _ = make_fake_futu({"place_order": (0, FakeDF([{"order_id": "1"}]))})
    api, _ = client(fake, allow_real_writes=True)
    api.place_order(
        7, "REAL", "HK", code="HK.00700", trd_side="SELL", qty=100, price=300.04
    )
    call = [c for c in calls if c[0] == "place_order"][0][2]
    assert call["trd_env"] == "REAL"
    assert call["price"] == 300.0  # HK 0.2 tick band


def test_place_order_dedupes_existing_remark_without_sending():
    existing = {
        "order_id": "old1",
        "remark": "key-dup",
        "price": 10.5,
        "order_status": "SUBMITTED",
    }
    fake, calls, _ = make_fake_futu(
        {
            "order_list_query": (0, FakeDF([existing])),
            "place_order": (0, FakeDF([{"order_id": "should-not-send"}])),
        }
    )
    api, _ = client(fake)
    result = api.place_order(
        90000001,
        "SIMULATE",
        "US",
        code="US.AAPL",
        trd_side="BUY",
        qty=1,
        price=10.5,
        idempotency_key="key-dup",
    )
    assert result["deduplicated"] is True
    assert result["orders"] == [existing]
    assert result["price"] == 10.5
    assert [c[0] for c in calls].count("place_order") == 0
    query = [c for c in calls if c[0] == "order_list_query"][0][2]
    assert query["acc_id"] == 90000001
    assert query["trd_env"] == "SIMULATE"


def test_place_order_does_not_send_when_dedupe_check_fails():
    fake, calls, _ = make_fake_futu({"order_list_query": (-1, "Connection lost")})
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            90000001,
            "SIMULATE",
            "US",
            code="US.AAPL",
            trd_side="BUY",
            qty=1,
            price=1,
            idempotency_key="key-x",
        )
    assert (err.value.code, err.value.retryable) == ("outcome_unknown", False)
    assert [c[0] for c in calls].count("place_order") == 0


def test_modify_and_cancel_use_modify_order_ops():
    fake, calls, _ = make_fake_futu({"modify_order": (0, FakeDF([{"order_id": "1"}]))})
    api, _ = client(fake)
    modified = api.modify_order(
        1, "SIMULATE", "US", order_id="55", qty=2, price=10.004, idempotency_key="k2"
    )
    assert modified["price"] == 10.0
    assert modified["idempotency_key"] == "k2"
    cancelled = api.cancel_order(
        1, "SIMULATE", "US", order_id="55", idempotency_key="k3"
    )
    assert (
        modified["requested_at"]
        <= modified["returned_at"]
        <= cancelled["requested_at"]
        <= cancelled["returned_at"]
    )
    assert cancelled["op"] == "CANCEL"
    assert cancelled["idempotency_key"] == "k3"
    ops = [c[2]["modify_order_op"] for c in calls if c[0] == "modify_order"]
    assert ops == ["NORMAL", "CANCEL"]


# --- MCP envelope ----------------------------------------------------------


def test_mcp_tool_wraps_success_and_error_envelopes(monkeypatch):
    fake, _, _ = make_fake_futu(
        {
            "get_acc_list": (0, FakeDF([{"acc_id": 7, "trd_env": "SIMULATE"}])),
            "place_order": (-1, "模拟交易不支持成交数据"),
        }
    )
    monkeypatch.setattr(
        "mcp_servers.futu_opend.server._client",
        lambda: FutuOpenD(OpenDConfig(timeout_seconds=1), futu_module=fake),
    )
    ok = futu_list_accounts()
    assert ok == {"ok": True, "data": [{"acc_id": 7, "trd_env": "SIMULATE"}]}
    failed = futu_place_order(
        7,
        "SIMULATE",
        "US",
        code="US.AAPL",
        trd_side="BUY",
        qty=1,
        price=1,
        idempotency_key="k9",
    )
    assert failed["ok"] is False
    assert failed["error"]["code"] == "unsupported"
    assert failed["error"]["retryable"] is False
    assert failed["error"]["idempotency_key"] == "k9"


# --- history / quota / options ----------------------------------------------


@pytest.mark.parametrize(
    ("message", "code", "retryable"),
    [
        ("历史K线额度已用完", "quota_exhausted", False),
        ("quota exceeded for this week", "quota_exhausted", False),
        ("请求获取实时K线接口前，请先订阅KL_Day数据", "not_subscribed", False),
        ("该账号没有权限查看该行情", "no_rights", False),
    ],
)
def test_classify_error_history_codes(message, code, retryable):
    err = classify_error(message, ret_code=-1)
    assert (err.code, err.retryable) == (code, retryable)


def test_history_kl_quota_reads_used_remain_and_detail():
    fake, calls, _ = make_fake_futu(
        {
            "get_history_kl_quota": (
                0,
                (232, 68, [{"code": "HK.00700", "name": "腾讯控股"}]),
            )
        }
    )
    api, _ = client(fake)
    assert api.history_kl_quota() == {
        "used": 232,
        "remain": 68,
        "detail": [{"code": "HK.00700", "name": "腾讯控股"}],
    }
    assert api.history_kl_quota(detail=False)["detail"] == []
    asks = [c[2]["get_detail"] for c in calls if c[0] == "get_history_kl_quota"]
    assert asks == [True, False]


def test_history_kline_follows_page_key_until_none():
    pages = [
        (
            0,
            FakeDF([{"code": "HK.00700", "time_key": "2026-12-01 00:00:00"}]),
            "page-2",
        ),
        (
            0,
            FakeDF([{"code": "HK.00700", "time_key": "2026-12-02 00:00:00"}]),
            None,
        ),
    ]

    def request(_kwargs):
        return pages.pop(0)

    fake, calls, _ = make_fake_futu({"request_history_kline": request})
    api, _ = client(fake)
    rows = api.history_kline("HK.00700", "2026-12-01", "2026-12-05")
    assert [r["time_key"] for r in rows] == [
        "2026-12-01 00:00:00",
        "2026-12-02 00:00:00",
    ]
    asks = [c[2] for c in calls if c[0] == "request_history_kline"]
    assert [a["page_req_key"] for a in asks] == [None, "page-2"]
    assert all(a["max_count"] == 1000 for a in asks)
    assert asks[0]["ktype"] == "K_DAY" and asks[0]["autype"] == "qfq"


def test_history_kline_surfaces_quota_error():
    fake, _, _ = make_fake_futu({"request_history_kline": (-1, "历史K线额度已用完")})
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        api.history_kline("HK.00700", "2026-12-01", "2026-12-05")
    assert err.value.code == "quota_exhausted"


def test_cur_kline_subscribes_first_and_clamps_num():
    fake, calls, _ = make_fake_futu(
        {"get_cur_kline": (0, FakeDF([{"code": "HK.00700", "time_key": "x"}]))}
    )
    api, _ = client(fake)
    rows = api.cur_kline("HK.00700", 5000, ktype="K_5M")
    assert len(rows) == 1
    quote_calls = [c for c in calls if c[1] == "quote" and c[0] != "init"]
    assert [c[0] for c in quote_calls] == ["subscribe", "get_cur_kline"]
    assert quote_calls[0][2]["args"] == (["HK.00700"], ["K_5M"])
    assert quote_calls[1][2]["num"] == 1000


def test_cur_kline_reports_a_failed_subscription():
    fake, calls, _ = make_fake_futu(
        {
            "subscribe": (-1, "没有权限订阅该行情"),
            "get_cur_kline": (0, FakeDF([{"code": "HK.00700"}])),
        }
    )
    api, _ = client(fake)
    with pytest.raises(FutuAdapterError) as err:
        api.cur_kline("HK.00700", 5)
    assert err.value.code == "no_rights"
    assert [c[0] for c in calls if c[1] == "quote"] == ["init", "subscribe"]


def test_option_expiration_date_filters_by_strike_time():
    rows = [
        {"strike_time": "2027-01-04", "option_expiry_date_distance": 5},
        {"strike_time": "2027-02-19", "option_expiry_date_distance": 51},
    ]
    fake, _, _ = make_fake_futu({"get_option_expiration_date": (0, FakeDF(rows))})
    api, _ = client(fake)
    got = api.option_expiration_date("US.AAPL", "2027-01-01", "2027-01-31")
    assert [r["strike_time"] for r in got] == ["2027-01-04"]
    assert len(api.option_expiration_date("US.AAPL")) == 2


def test_option_chain_passes_expiry_dates_and_type():
    fake, calls, _ = make_fake_futu(
        {"get_option_chain": (0, FakeDF([{"code": "US.AAPL270104C265000"}]))}
    )
    api, _ = client(fake)
    rows = api.option_chain("US.AAPL", "2027-01-04", "2027-01-15", "CALL")
    assert rows[0]["code"] == "US.AAPL270104C265000"
    ask = [c for c in calls if c[0] == "get_option_chain"][0][2]
    assert (ask["start"], ask["end"], ask["option_type"]) == (
        "2027-01-04",
        "2027-01-15",
        "CALL",
    )


def test_option_quote_builds_sdk_legs_and_validates():
    class Leg:
        pass

    fake, calls, _ = make_fake_futu({"get_option_quote": (0, FakeDF([{"delta": 0.5}]))})
    fake.OptionStrategyLeg = Leg
    api, _ = client(fake)
    rows = api.option_quote(
        [{"code": "US.AAPL270104C265000", "action": "BUY", "quantity": 2}]
    )
    assert rows[0]["delta"] == 0.5
    leg = [c for c in calls if c[0] == "get_option_quote"][0][2]["args"][0][0]
    assert (leg.code, leg.action, leg.quantity) == (
        "US.AAPL270104C265000",
        "BUY",
        2.0,
    )
    for bad in ([], [{"code": "X", "quantity": 0}], [{"quantity": 1}]):
        with pytest.raises(FutuAdapterError) as err:
            api.option_quote(bad)
        assert err.value.code == "invalid_argument"


def test_market_state_and_stock_filter_calls():
    fake, calls, _ = make_fake_futu(
        {
            "get_market_state": (
                0,
                FakeDF([{"code": "HK.00700", "market_state": "CLOSED"}]),
            ),
            "get_stock_filter": (0, FakeDF([{"code": "HK.00700"}])),
        }
    )
    api, _ = client(fake)
    assert api.market_state(["HK.00700"])[0]["market_state"] == "CLOSED"
    assert (
        api.stock_filter("HK", num=50, plate_code="HK.BK1001")[0]["code"] == "HK.00700"
    )
    ask = [c for c in calls if c[0] == "get_stock_filter"][0][2]
    assert (ask["market"], ask["num"], ask["plate_code"]) == ("HK", 50, "HK.BK1001")


def test_mcp_history_kline_tool_uses_the_cache(monkeypatch, tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.setenv("FUTU_HISTORY_DIR", str(tmp_path))
    calls = []
    bars = [
        {
            "code": "HK.00700",
            "time_key": f"2026-12-0{day} 00:00:00",
            "open": 101,
            "high": 103,
            "low": 99,
            "close": 102,
            "volume": 500,
        }
        for day in (1, 2)
    ]

    def request(kwargs):
        calls.append(kwargs)
        return (
            0,
            FakeDF(bars),
            None,
        )

    fake, _, _ = make_fake_futu({"request_history_kline": request})
    monkeypatch.setattr(
        "mcp_servers.futu_opend.server._client",
        lambda: FutuOpenD(OpenDConfig(timeout_seconds=1), futu_module=fake),
    )
    from mcp_servers.futu_opend.server import futu_history_kline

    call = ("HK.00700", "2026-12-01", "2026-12-02", "K_DAY", "QFQ")
    first = futu_history_kline(*call)
    second = futu_history_kline(*call)
    version = datetime.now(ZoneInfo("Asia/Hong_Kong")).date().isoformat()
    assert (
        first
        == second
        == {
            "ok": True,
            "data": [
                {
                    **bar,
                    "ktype": "K_DAY",
                    "autype": "qfq",
                    "adjustment_version": version,
                }
                for bar in bars
            ],
        }
    )
    assert len(calls) == 1


# --- trade unlock -----------------------------------------------------------

_MD5 = "9f86d081884c7d659a2feaa0c55ad015"


def test_config_reads_unlock_md5_from_env_and_hides_it(monkeypatch):
    monkeypatch.setenv("FUTU_TRADE_UNLOCK_PASSWORD_MD5", f"  {_MD5} ")
    cfg = OpenDConfig.from_env()
    assert cfg.unlock_password_md5 == _MD5
    assert _MD5 not in repr(cfg)
    monkeypatch.delenv("FUTU_TRADE_UNLOCK_PASSWORD_MD5")
    assert OpenDConfig.from_env().unlock_password_md5 is None


def test_place_order_auto_unlocks_when_password_configured():
    fake, calls, _ = make_fake_futu(
        {
            "unlock_trade": (0, None),
            "place_order": (0, FakeDF([{"order_id": "1"}])),
        }
    )
    api, _ = client(fake, allow_real_writes=True, unlock_password_md5=_MD5)
    result = api.place_order(
        7, "REAL", "US", code="US.AAPL", trd_side="BUY", qty=1, price=10.0
    )
    names = [
        c[0] for c in calls if c[1] == "trade" and c[0] not in {"init", "get_acc_list"}
    ]
    assert names == ["unlock_trade", "place_order"]
    unlock = [c for c in calls if c[0] == "unlock_trade"][0][2]
    assert unlock == {"password_md5": _MD5, "is_unlock": True}
    assert result["orders"][0]["order_id"] == "1"
    assert _MD5 not in str(result)


def test_no_password_skips_unlock_and_does_not_block_real():
    fake, calls, _ = make_fake_futu({"place_order": (0, FakeDF([{"order_id": "1"}]))})
    api, _ = client(fake, allow_real_writes=True)
    api.place_order(7, "REAL", "US", code="US.AAPL", trd_side="BUY", qty=1, price=10.0)
    assert not [c for c in calls if c[0] == "unlock_trade"]
    assert [
        c[0] for c in calls if c[1] == "trade" and c[0] not in {"init", "get_acc_list"}
    ] == ["place_order"]


def test_trade_locked_error_is_classified_and_actionable():
    fake, _, _ = make_fake_futu({"place_order": (-1, "交易未解锁，请先解锁")})
    api, _ = client(fake, allow_real_writes=True)
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            7, "REAL", "US", code="US.AAPL", trd_side="BUY", qty=1, price=10.0
        )
    assert err.value.code == "trade_locked"
    assert err.value.retryable is False
    assert "FUTU_TRADE_UNLOCK_PASSWORD_MD5" in err.value.message


def test_unlock_trade_uses_explicit_or_config_md5_and_never_leaks():
    fake, calls, _ = make_fake_futu({"unlock_trade": (0, None)})
    api, _ = client(fake, allow_real_writes=True)
    assert api.unlock_trade(_MD5) == {"unlocked": True}
    assert calls[-1][0] == "unlock_trade"
    assert calls[-1][2] == {"password_md5": _MD5, "is_unlock": True}

    api2, _ = client(fake, allow_real_writes=True, unlock_password_md5=_MD5)
    assert api2.unlock_trade(is_unlock=False) == {"unlocked": False}
    assert calls[-1][2] == {"password_md5": _MD5, "is_unlock": False}

    with pytest.raises(FutuAdapterError) as err:
        api.unlock_trade()
    assert err.value.code == "invalid_argument"
    assert _MD5 not in str(err.value.as_dict())


def test_unlock_failure_is_classified_without_leaking_md5():
    fake, _, _ = make_fake_futu({"unlock_trade": (-1, "解锁失败：密码错误")})
    api, _ = client(fake, allow_real_writes=True, unlock_password_md5=_MD5)
    with pytest.raises(FutuAdapterError) as err:
        api.unlock_trade()
    assert err.value.code == "trade_locked"
    assert _MD5 not in str(err.value.as_dict())
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            7, "REAL", "US", code="US.AAPL", trd_side="BUY", qty=1, price=10.0
        )
    assert err.value.code == "trade_locked"
    assert _MD5 not in str(err.value.as_dict())


def test_read_call_does_not_unlock_and_is_not_blocked_by_bad_password():
    fake, calls, _ = make_fake_futu(
        {
            "unlock_trade": (-1, "解锁失败：密码错误"),
            "get_acc_list": (0, FakeDF([{"acc_id": 1}])),
        }
    )
    api, _ = client(fake, allow_real_writes=True, unlock_password_md5=_MD5)
    assert api.list_accounts() == [{"acc_id": 1}]
    assert not [c for c in calls if c[0] == "unlock_trade"]


def test_write_stops_when_auto_unlock_fails():
    fake, calls, _ = make_fake_futu(
        {
            "unlock_trade": (-1, "解锁失败：密码错误"),
            "place_order": (0, FakeDF([{"order_id": "1"}])),
        }
    )
    api, _ = client(fake, allow_real_writes=True, unlock_password_md5=_MD5)
    with pytest.raises(FutuAdapterError) as err:
        api.place_order(
            7, "REAL", "US", code="US.AAPL", trd_side="BUY", qty=1, price=10.0
        )
    assert err.value.code == "trade_locked"
    assert not [c for c in calls if c[0] == "place_order"]


@pytest.mark.parametrize("env", ["REAL", "SIMULATE", ""])
def test_only_verified_simulation_writes_reach_sdk(env):
    fake, calls, _ = make_fake_futu(
        {"get_acc_list": (0, FakeDF([{"acc_id": 42, "trd_env": "REAL"}]))}
    )
    api, _ = client(fake, unlock_password_md5=_MD5)
    for fn, args in [
        (api.place_order, dict(code="HK.03988", qty=1, trd_side="BUY")),
        (api.modify_order, dict(order_id="1")),
        (api.cancel_order, dict(order_id="1")),
    ]:
        with pytest.raises(FutuAdapterError, match="SIMULATE"):
            fn(42, env, "HK", **args)
    assert not {c[0] for c in calls} & {"place_order", "modify_order", "unlock_trade"}


def test_hk_equity_and_option_do_not_share_spreads():
    assert round_price("HK", 6.155) == 6.155
    assert round_price("HK", 24.12) == 24.12
    assert round_price("HK", 24.11, code="HK.TCH270108C300000") == 24.11


def test_fee_query_uses_the_named_account_and_order_list():
    fake, calls, _ = make_fake_futu(
        {"order_fee_query": (0, FakeDF([{"order_id": "11", "fee_amount": 0}]))}
    )
    api, _ = client(fake)
    assert api.order_fees(7, "SIMULATE", "US", ["11"])[0]["fee_amount"] == 0
    assert calls[-1][2] == {"order_id_list": ["11"], "acc_id": 7, "trd_env": "SIMULATE"}


@pytest.mark.parametrize(
    "tool", ["futu_place_order", "futu_modify_order", "futu_cancel_order"]
)
def test_loopback_rejects_live_requests_before_constructing_client(monkeypatch, tool):
    from mcp_servers.futu_opend import server
    from src.server.futu_opend_adapter.server import _simulation_only

    monkeypatch.setattr(
        server, "_client", lambda: pytest.fail("client must not be constructed")
    )
    kwargs = (
        {"code": "HK.03988", "trd_side": "BUY", "qty": 1}
        if tool == "futu_place_order"
        else {"order_id": "1"}
    )
    response = _simulation_only(getattr(server, tool))(7, "REAL", "HK", **kwargs)
    assert not response["ok"] and response["error"]["code"] == "forbidden"

"""Rotation review: compare executing a rotation vs holding unchanged.

Scenarios: rotation wins, rotation profitable but underperforms (negative
contribution), rotation loses, and missing prices / no enter.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.server.app.rotation import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services.rotation_review import (
    RotationComparePriceMissing,
    compare_rotation,
)
from src.server.services.rotation import RotationInvalid

pytestmark = pytest.mark.enable_socket


def _actions(*pairs):
    return [{"code": code, "action": action} for code, action in pairs]


def test_rotation_wins_and_fees_are_charged_both_sides():
    result = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
        {"AAA.US": 10.0, "BBB.US": 10.0},
        {"AAA.US": 9.0, "BBB.US": 12.0},
        0.0,
    )
    assert result["initial_equity"] == pytest.approx(1000.0)
    assert result["end_value_a"] == pytest.approx(1200.0)
    assert result["end_value_b"] == pytest.approx(900.0)
    assert result["pnl_a"] == pytest.approx(200.0)
    assert result["pnl_b"] == pytest.approx(-100.0)
    assert result["diff"] == pytest.approx(300.0)
    assert result["negative_contribution"] is False
    assert result["negative_contribution_reason"] is None
    assert [t["side"] for t in result["trades"]] == ["sell", "buy"]
    assert result["trades"][1]["qty"] == 100
    assert result["costs_a"] == 0.0
    assert result["skipped"] == []

    # 10 bps per side: sell 1000 - 1.0 = 999 cash; buy 99 shares (990 + 0.99 fee),
    # 8.01 cash left; end = 99 * 12 + 8.01 = 1196.01.
    with_cost = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
        {"AAA.US": 10.0, "BBB.US": 10.0},
        {"AAA.US": 9.0, "BBB.US": 12.0},
        0.0,
        cost_bps=10.0,
    )
    sell, buy = with_cost["trades"]
    assert sell["fee"] == pytest.approx(1.0)
    assert buy["qty"] == 99
    assert buy["fee"] == pytest.approx(0.99)
    assert with_cost["costs_a"] == pytest.approx(1.99)
    assert with_cost["end_value_a"] == pytest.approx(99 * 12.0 + 8.01)
    assert with_cost["end_value_b"] == pytest.approx(900.0)


def test_profitable_but_underperforming_is_negative_contribution():
    result = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
        {"AAA.US": 10.0, "BBB.US": 10.0},
        {"AAA.US": 20.0, "BBB.US": 12.0},
        0.0,
    )
    assert result["pnl_a"] == pytest.approx(200.0)
    assert result["end_value_a"] == pytest.approx(1200.0)
    assert result["end_value_b"] == pytest.approx(2000.0)
    assert result["diff"] == pytest.approx(-800.0)
    assert result["negative_contribution"] is True
    reason = result["negative_contribution_reason"]
    assert "负贡献" in reason and "持有不动" in reason
    assert "跑输 40.00%" in reason


def test_rotation_loses_but_is_not_negative_contribution():
    result = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
        {"AAA.US": 10.0, "BBB.US": 10.0},
        {"AAA.US": 10.0, "BBB.US": 8.0},
        0.0,
    )
    assert result["pnl_a"] == pytest.approx(-200.0)
    assert result["end_value_b"] == pytest.approx(1000.0)
    assert result["diff"] == pytest.approx(-200.0)
    # Loss is not "profitable yet underperforming", so not flagged as 负贡献.
    assert result["negative_contribution"] is False
    assert result["negative_contribution_reason"] is None


def test_no_enter_matches_hold_when_nothing_trades():
    result = compare_rotation(
        {"AAA.US": 100, "CCC.US": 50},
        _actions(("AAA.US", "hold"), ("CCC.US", "hold"), ("ZZZ.US", "watch")),
        {"AAA.US": 10.0, "CCC.US": 20.0},
        {"AAA.US": 8.0, "CCC.US": 25.0},
        500.0,
        cost_bps=10.0,
    )
    assert result["end_value_a"] == pytest.approx(result["end_value_b"])
    assert result["diff"] == pytest.approx(0.0)
    assert result["pnl_b"] == pytest.approx(-200.0 + 250.0)
    assert result["trades"] == []
    assert result["costs_a"] == 0.0
    assert result["negative_contribution"] is False


def test_exit_without_enter_holds_cash_and_avoids_the_drop():
    result = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit")),
        {"AAA.US": 10.0},
        {"AAA.US": 8.0},
        0.0,
    )
    assert result["end_value_a"] == pytest.approx(1000.0)
    assert result["end_value_b"] == pytest.approx(800.0)
    assert result["diff"] == pytest.approx(200.0)
    assert result["negative_contribution"] is False


def test_missing_prices_raise_instead_of_guessing():
    with pytest.raises(RotationComparePriceMissing) as exc:
        compare_rotation(
            {"AAA.US": 100},
            _actions(("AAA.US", "hold"), ("BBB.US", "enter")),
            {"AAA.US": 10.0},  # BBB.US start missing
            {"AAA.US": 11.0, "BBB.US": 12.0},
            0.0,
        )
    assert exc.value.missing_start == ["BBB.US"]
    assert exc.value.missing_end == []
    assert "BBB.US" in str(exc.value)

    with pytest.raises(RotationComparePriceMissing) as exc:
        compare_rotation(
            {"AAA.US": 100},
            _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
            {"AAA.US": 10.0, "BBB.US": 10.0},
            {"BBB.US": 12.0},  # AAA.US end missing: portfolio B still holds it
            0.0,
        )
    assert exc.value.missing_start == []
    assert exc.value.missing_end == ["AAA.US"]


def test_budget_modes_and_skips():
    actions = _actions(("AAA.US", "exit"), ("BBB.US", "enter"), ("DDD.US", "enter"))
    p0 = {"AAA.US": 10.0, "BBB.US": 10.0, "DDD.US": 10.0}
    p1 = {"AAA.US": 10.0, "BBB.US": 10.0, "DDD.US": 10.0}

    # Equal split of the 1000 cash among two enters -> 500 each -> 50 shares.
    equal = compare_rotation({"AAA.US": 100}, actions, p0, p1, 0.0)
    assert {t["code"]: t["qty"] for t in equal["trades"] if t["side"] == "buy"} == {
        "BBB.US": 50,
        "DDD.US": 50,
    }

    # Per-position cash budget.
    per_cash = compare_rotation({"AAA.US": 100}, actions, p0, p1, 0.0, budget=250.0)
    assert {t["code"]: t["qty"] for t in per_cash["trades"] if t["side"] == "buy"} == {
        "BBB.US": 25,
        "DDD.US": 25,
    }
    assert per_cash["cash_a_end"] == pytest.approx(500.0)

    # Target weights of the initial equity (1000): 0.6 and 0.4.
    weights = compare_rotation(
        {"AAA.US": 100}, actions, p0, p1, 0.0, budget={"BBB.US": 0.6, "DDD.US": 0.4}
    )
    assert {t["code"]: t["qty"] for t in weights["trades"] if t["side"] == "buy"} == {
        "BBB.US": 60,
        "DDD.US": 40,
    }

    # Exit of a code not held and an enter with zero budget are skipped, not guessed.
    skipped = compare_rotation(
        {"AAA.US": 100},
        _actions(
            ("AAA.US", "exit"),
            ("NOPE.US", "exit"),
            ("BBB.US", "enter"),
            ("DDD.US", "enter"),
        ),
        p0,
        p1,
        0.0,
        budget={"BBB.US": 0.5},
    )
    reasons = {(s["code"], s["action"]): s["reason"] for s in skipped["skipped"]}
    assert set(reasons) == {("NOPE.US", "exit"), ("DDD.US", "enter")}
    assert "初始持仓" in reasons[("NOPE.US", "exit")]
    assert "预算" in reasons[("DDD.US", "enter")]


def test_fee_fn_overrides_cost_bps_and_must_return_non_negative():
    calls = []

    def fee(code, side, price, qty):
        calls.append((code, side))
        return 7.5

    result = compare_rotation(
        {"AAA.US": 100},
        _actions(("AAA.US", "exit"), ("BBB.US", "enter")),
        {"AAA.US": 10.0, "BBB.US": 10.0},
        {"AAA.US": 10.0, "BBB.US": 10.0},
        0.0,
        cost_bps=999.0,
        fee_fn=fee,
    )
    # The buy backs off from 100 to 99 shares to fit the fee, so fee_fn may run twice.
    assert calls[0] == ("AAA.US", "sell")
    assert all(call == ("BBB.US", "buy") for call in calls[1:])
    assert result["costs_a"] == pytest.approx(15.0)
    assert result["trades"][1]["qty"] == 98  # 992.5 cash, 7.5 fee each -> 98 shares
    with pytest.raises(RotationInvalid):
        compare_rotation(
            {"AAA.US": 100},
            _actions(("AAA.US", "exit")),
            {"AAA.US": 10.0},
            {"AAA.US": 10.0},
            0.0,
            fee_fn=lambda *a: -1.0,
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"initial_holdings": {"AAA.US": 0}},
        {"initial_holdings": {"AAA.US": -1}},
        {"actions": [{"code": "AAA.US", "action": "buy"}]},
        {
            "actions": [
                {"code": "AAA.US", "action": "hold"},
                {"code": "AAA.US", "action": "exit"},
            ]
        },
        {"cash_start": -1.0},
        {"cost_bps": -1.0},
        {"budget": -1.0},
        {"prices_start": {"AAA.US": 0.0}},
    ],
)
def test_invalid_inputs_are_rejected(kwargs):
    base = dict(
        initial_holdings={"AAA.US": 100},
        actions=_actions(("AAA.US", "hold")),
        prices_start={"AAA.US": 10.0},
        prices_end={"AAA.US": 10.0},
        cash_start=0.0,
    )
    initial_holdings = base.pop("initial_holdings")
    actions = base.pop("actions")
    prices_start = base.pop("prices_start")
    prices_end = base.pop("prices_end")
    cash_start = base.pop("cash_start")
    kwargs.setdefault("initial_holdings", initial_holdings)
    kwargs.setdefault("actions", actions)
    kwargs.setdefault("prices_start", prices_start)
    kwargs.setdefault("prices_end", prices_end)
    kwargs.setdefault("cash_start", cash_start)
    with pytest.raises(RotationInvalid):
        compare_rotation(**kwargs)


def _api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: Principal(
        user_id="owner-a", auth="session"
    )
    return app


@pytest.mark.pack("finance")
@pytest.mark.asyncio
async def test_compare_api_returns_result_and_rejects_bad_action():
    payload = {
        "initial_holdings": {"AAA.US": 100},
        "actions": [
            {"code": "AAA.US", "action": "exit"},
            {"code": "BBB.US", "action": "enter"},
        ],
        "prices_start": {"AAA.US": 10.0, "BBB.US": 10.0},
        "prices_end": {"AAA.US": 20.0, "BBB.US": 12.0},
        "cash_start": 0.0,
        "cost_bps": 10.0,
    }
    async with AsyncClient(
        transport=ASGITransport(app=_api_app()), base_url="http://test"
    ) as client:
        response = await client.post("/api/v1/rotation/compare", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["negative_contribution"] is True
        assert body["diff"] == pytest.approx(-803.99, abs=0.05)

        bad = {**payload, "actions": [{"code": "AAA.US", "action": "buy"}]}
        response = await client.post("/api/v1/rotation/compare", json=bad)
        assert response.status_code == 422
        assert response.json()["detail"]["type"] == "invalid"


def test_regression_lot_multiplier_and_gross_label():
    result = compare_rotation(
        {},
        _actions(("A.US", "enter")),
        {"A.US": 2},
        {"A.US": 3},
        1100,
        lot_sizes={"A.US": 2},
        multipliers={"A.US": 100},
    )
    assert result["trades"][0]["qty"] == 4
    assert result["diff"] == 400
    assert result["return_basis"] == "gross"


def test_hk_round_lots_leave_odd_shares_and_do_not_mix_usd():
    p = {"HK.00700": 40}
    result = compare_rotation(
        {"HK.00700": 150},
        _actions(("HK.00700", "exit")),
        p,
        p,
        lot_sizes={"HK.00700": 100},
        cost_bps=5,
    )
    assert result["positions_a_end"] == {"HK.00700": 50}
    assert result["gross_diff"] == 0 and result["net_diff"] == -2
    prices = {**p, "US.AAPL": 40}
    with pytest.raises(RotationInvalid, match="mixed currencies"):
        compare_rotation(
            {"HK.00700": 100}, _actions(("US.AAPL", "enter")), prices, prices
        )

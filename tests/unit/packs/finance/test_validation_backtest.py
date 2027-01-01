"""Backtest engine tests: templates, costs, look-ahead safety, candidate gates."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.packs.finance.validation.backtest import run_backtest
from src.packs.finance.validation.fees import compute_fee
from src.packs.finance.validation.gates import evaluate_layers

pytestmark = pytest.mark.pack("finance")


def make_bars(
    closes: list[float],
    *,
    volumes: list[float] | None = None,
    start: date = date(2026, 1, 2),
) -> list[dict]:
    bars = []
    for i, close in enumerate(closes):
        prev = closes[i - 1] if i else close
        open_ = prev
        volume = volumes[i] if volumes is not None else 1_000_000.0
        bars.append(
            {
                "time_key": (start + timedelta(days=i)).isoformat(),
                "open": open_,
                "high": max(open_, close) * 1.001,
                "low": min(open_, close) * 0.999,
                "close": close,
                "volume": volume,
                "turnover": close * volume,
            }
        )
    return bars


def stable_trials(seed: int = 42, periods: int = 40, n_trials: int = 6):
    import numpy as np

    rng = np.random.default_rng(seed)
    strong = rng.normal(0.006, 0.008, size=periods).tolist()
    noise = [rng.normal(0.0, 0.01, size=periods).tolist() for _ in range(n_trials - 1)]
    return [strong] + noise


def make_paper() -> dict:
    return {
        "open_positions": [{"symbol": "TEST.HK", "market": "HK", "new_risk": 0.004}],
        "closed_trades": [0.01] * 30,
        "oos_returns": [0.005 + (i % 3) * 0.001 for i in range(30)],
    }


TREND_PARAMS = {
    "ma_window": 20,
    "lookback": 20,
    "min_return": 0.03,
    "band": None,
    "arm_gain": 0.15,
    "give_back": 0.05,
    "stale_days": 10,
    "stale_max_return": 0.02,
    "target_weight": 1.0,
    "lot_size": 1,
    "min_holding_bars": 1,
}
BREAKOUT_PARAMS = {
    "breakout_window": 20,
    "volume_window": 20,
    "volume_ratio": 1.5,
    "stop_loss": 0.05,
    "take_profit": 0.15,
    "max_holding_days": 10,
    "target_weight": 1.0,
    "lot_size": 1,
    "min_holding_bars": 1,
}


def run(bars, template, params=None, **kwargs):
    """Explicit fixture params/capital/costs for the engine's required args."""
    kwargs.setdefault("code", "TEST.HK")
    kwargs.setdefault("initial_capital", 100_000.0)
    kwargs.setdefault("slippage_bps", 0.0)
    kwargs.setdefault("impact_bps", 0.0)
    base = {"trend": TREND_PARAMS, "breakout": BREAKOUT_PARAMS}.get(template)
    if base is not None:
        params = {**base, **(params or {})}
    return run_backtest(bars, template, params, **kwargs)


def index_of(bars: list[dict]) -> dict[str, int]:
    return {bar["time_key"]: i for i, bar in enumerate(bars)}


# --------------------------------------------------------------------------- trend


def test_trend_uptrend_profitable_t1_fill() -> None:
    closes = [100.0 * (1.01**i) for i in range(60)]
    bars = make_bars(closes)
    result = run(bars, "trend", code="TEST.HK")
    trades = result["trades"]
    assert trades
    assert result["metrics"]["total_return"] > 0
    assert result["metrics"]["win_rate"] == 1.0
    idx = index_of(bars)
    for trade in trades:
        assert trade["holding_period"] >= 1
        assert trade["entry_price"] == bars[idx[trade["entry_time"]]]["open"]
        assert trade["exit_time"] == bars[idx[trade["exit_time"]]]["time_key"]
        assert trade["fees"] > 0
        assert trade["net_return"] < trade["gross_return"]
        assert trade["net_return"] == pytest.approx(
            (trade["cashflow"] - trade["fees"] - trade["slippage"] - trade["impact"])
            / trade["capital"]
        )
    final_equity = result["equity_curve"][bars[-1]["time_key"]]
    assert final_equity == pytest.approx(
        100_000.0 + sum(t["cashflow"] - t["fees"] for t in trades)
    )


def test_trend_falling_market_no_trade() -> None:
    bars = make_bars([100.0 * (0.99**i) for i in range(60)])
    result = run(bars, "trend")
    assert result["trades"] == []
    assert result["metrics"]["n_trades"] == 0
    assert result["metrics"]["total_return"] == 0.0
    assert set(result["equity_curve"].values()) == {100_000.0}


def test_trend_trailing_stop_exits_profitable() -> None:
    closes = [100.0] * 20 + [104.0, 108.0, 112.0, 116.0, 120.0, 124.0] + [110.0, 108.0]
    bars = make_bars(closes)
    result = run(bars, "trend")
    trades = result["trades"]
    assert trades
    assert trades[0]["exit_reason"] == "trailing_stop"
    assert trades[0]["net_return"] > 0


def test_trend_band_stop_loss() -> None:
    closes = [100.0] * 20 + [105.0, 110.25, 115.76, 98.0, 98.0]
    bars = make_bars(closes)
    result = run(bars, "trend", {"band": 0.05})
    trades = result["trades"]
    assert trades
    assert trades[0]["exit_reason"] == "stop_loss"
    assert trades[0]["net_return"] < 0
    assert result["metrics"]["total_return"] < 0


# --------------------------------------------------------------------------- breakout


def test_breakout_flat_market_no_trade() -> None:
    bars = make_bars([100.0] * 40)
    result = run(bars, "breakout")
    assert result["trades"] == []


def test_breakout_entry_and_stop_loss() -> None:
    closes = [100.0] * 25 + [105.0, 105.0, 98.0, 98.0]
    volumes = [1_000_000.0] * 25 + [3_000_000.0, 1_000_000.0, 1_000_000.0, 1_000_000.0]
    bars = make_bars(closes, volumes=volumes)
    result = run(bars, "breakout")
    trades = result["trades"]
    assert len(trades) == 1
    trade = trades[0]
    idx = index_of(bars)
    assert idx[trade["entry_time"]] == 26  # signal on bar 25, fill next open
    assert trade["entry_price"] == bars[26]["open"]
    assert trade["exit_reason"] == "stop_loss"
    assert trade["net_return"] < trade["gross_return"] < 0


# --------------------------------------------------------------------------- safety


def test_future_bars_do_not_change_past_decisions() -> None:
    closes = [100.0 * (1.008**i) + (3.0 if i % 5 == 0 else 0.0) for i in range(80)]
    base_bars = make_bars(closes)
    base = run(base_bars, "trend")
    cutoff = 69

    changed_bars = [dict(bar) for bar in base_bars]
    for i in range(70, len(changed_bars)):
        changed_bars[i] = {
            **changed_bars[i],
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
        }
    changed = run(changed_bars, "trend")

    idx = index_of(base_bars)
    cutoff_key = base_bars[cutoff]["time_key"]

    def past_entries(result: dict) -> list[tuple]:
        return [
            (t["entry_time"], t["entry_price"], t["qty"])
            for t in result["trades"]
            if idx[t["entry_time"]] < cutoff
        ]

    def past_closed(result: dict) -> list[dict]:
        return [
            t
            for t in result["trades"]
            if idx[t["exit_time"]] <= cutoff and idx[t["entry_time"]] < cutoff
        ]

    assert base["trades"], "fixture must trade"
    assert past_entries(base) == past_entries(changed)
    assert past_closed(base) == past_closed(changed)
    assert all(t["exit_time"] <= cutoff_key for t in past_closed(base))


def test_time_key_must_be_strictly_increasing() -> None:
    bars = make_bars([100.0] * 5)
    with pytest.raises(ValueError, match="strictly increasing"):
        run([bars[0], bars[0], *bars[1:]], "trend")
    with pytest.raises(ValueError, match="strictly increasing"):
        run(list(reversed(bars)), "trend")


# --------------------------------------------------------------------------- costs


def test_fees_slippage_and_impact_match_schedule() -> None:
    bars = make_bars([100.0 * (1.01**i) for i in range(60)])
    result = run(
        bars,
        "trend",
        initial_capital=100_000.0,
        slippage_bps=5.0,
        impact_bps=2.0,
        code="TEST.HK",
    )
    trade = result["trades"][0]
    expected_fees = float(
        compute_fee(
            market="HK",
            instrument="stock",
            side="buy",
            price=trade["entry_price"],
            quantity=trade["qty"],
        ).total
    ) + float(
        compute_fee(
            market="HK",
            instrument="stock",
            side="sell",
            price=trade["exit_price"],
            quantity=trade["qty"],
        ).total
    )
    assert trade["fees"] == pytest.approx(expected_fees)
    assert trade["slippage"] == pytest.approx(
        trade["qty"] * (trade["entry_price"] + trade["exit_price"]) * 5.0 / 1e4
    )
    assert trade["impact"] == pytest.approx(
        trade["qty"] * (trade["entry_price"] + trade["exit_price"]) * 2.0 / 1e4
    )
    assert trade["net_return"] == pytest.approx(
        trade["gross_return"]
        - (trade["fees"] + trade["slippage"] + trade["impact"]) / trade["capital"]
    )
    assert result["metrics"]["total_fees"] > 0
    assert result["metrics"]["total_slippage"] > 0
    assert result["metrics"]["total_impact"] > 0


# --------------------------------------------------------------------------- gates


def test_candidate_runs_through_validation_gates() -> None:
    bars = make_bars([100.0 * (1.01**i) for i in range(60)])
    trials = stable_trials()
    result = run(
        bars,
        "trend",
        code="TEST.HK",
        available_depth=1_000_000,
        trials=trials,
        strategy_returns=trials[0],
        paper=make_paper(),
        data={
            "adjusted_prices": True,
            "calendar_consistent": True,
            "source_time": "2026-01-02T00:00:00Z",
            "decision_time": "2026-01-02T00:00:00Z",
        },
    )
    for trade in result["trades"]:
        trade["benchmark_return"] = 0.0
    layers = evaluate_layers(
        result["candidate"],
        {
            "L1": {"min_risk_groups": 1},
            "L2": {"pbo_max": 0.5},
            "L3": {"require_positive_net": True},
            "L4": {"min_closed_trades": 1},
        },
    )
    for name in ("L0", "L1", "L2", "L3", "L4"):
        assert layers[name]["passed"], (name, layers[name]["reasons"])
    assert layers["passed"] is True

    # Without caller-supplied family / paper the gates report gaps, not errors.
    bare = run(bars, "trend", code="TEST.HK")["candidate"]
    verdict = evaluate_layers(bare, {"L1": {"min_risk_groups": 1}})
    assert not verdict["L0"]["passed"]
    # No benchmark supplied: L1 reports it missing instead of assuming 0.
    assert "benchmark_missing" in verdict["L1"]["gaps"]
    assert verdict["L1"]["passed"] is False
    assert "missing_depth" in verdict["L3"]["gaps"]
    assert "trials_missing" in verdict["L2"]["gaps"]
    assert "paper_missing" in verdict["L4"]["gaps"]


def test_invalid_template_and_params_rejected() -> None:
    bars = make_bars([100.0] * 5)
    with pytest.raises(ValueError, match="unknown template"):
        run(bars, "mean_reversion")
    with pytest.raises(ValueError, match="unknown params"):
        run(bars, "trend", {"not_a_param": 1})


def test_params_and_cost_assumptions_are_required() -> None:
    bars = make_bars([100.0] * 5)
    with pytest.raises(ValueError, match="missing params"):
        run_backtest(
            bars,
            "trend",
            {"ma_window": 20},
            initial_capital=100_000.0,
            slippage_bps=0.0,
            impact_bps=0.0,
        )
    with pytest.raises(ValueError, match="must be an object"):
        run_backtest(
            bars,
            "trend",
            None,
            initial_capital=100_000.0,
            slippage_bps=0.0,
            impact_bps=0.0,
        )
    with pytest.raises(TypeError):
        run_backtest(bars, "trend", TREND_PARAMS)


def test_regression_entry_does_not_depend_on_future_length():
    bars = make_bars([10, 11, 12, 13])
    args = {"ma_window": 2, "lookback": 1}
    short = run(bars[:3], "trend", args, code="US.AAPL", settle_at_end=False)
    long = run(bars, "trend", args, code="US.AAPL", settle_at_end=False)
    assert (
        short["open_position"]["entry_time"]
        == long["open_position"]["entry_time"]
        == bars[2]["time_key"]
    )
    assert (
        short["equity_curve"][bars[2]["time_key"]]
        == long["equity_curve"][bars[2]["time_key"]]
    )
    with pytest.raises(ValueError, match="market"):
        run(bars, "trend", args, code="AAPL")


@pytest.mark.parametrize(
    "template,extra",
    [
        ("event", {"window_days": 1}),
        ("orb", {"opening_minutes": 1}),
        ("options_hedge", {"contract_multiplier": 50, "lookback": 1, "min_return": 0}),
    ],
)
def test_new_templates_next_open(template, extra):
    p = dict(
        stop_loss=0.2,
        take_profit=0.2,
        max_holding_days=2,
        target_weight=0.5,
        lot_size=1,
        min_holding_bars=1,
        **extra,
    )
    bars = make_bars([10, 12, 13, 14])
    for i, b in enumerate(bars):
        b.update(time_key=f"2026-01-02T09:3{i}:00", event=i == 1)
    trade = run(bars, template, p)["trades"][0]
    assert trade["entry_time"] == bars[2]["time_key"]
    assert trade["capital"] == trade["qty"] * 12 * extra.get("contract_multiplier", 1)
    if template == "orb":
        del bars[0]["low"]
        with pytest.raises(ValueError, match="low"):
            run(bars, template, p)


def test_daily_event_uses_exchange_close():
    bars = make_bars([10, 11, 12])
    for i, b in enumerate(bars):
        b["event"] = i == 0
    bars[0]["event_available_at"] = "2026-01-02T08:00:00"
    params = dict(
        window_days=1,
        stop_loss=0.1,
        take_profit=0.1,
        max_holding_days=2,
        target_weight=0.5,
        lot_size=1,
        min_holding_bars=1,
    )
    assert run(bars, "event", params)["trades"][0]["entry_time"] == bars[1]["time_key"]
    bars[0]["event_available_at"] = "2026-01-02T08:00:01+00:00"
    with pytest.raises(ValueError, match="not yet observable"):
        run(bars, "event", params)

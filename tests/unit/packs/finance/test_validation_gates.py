"""Layer-by-layer gate tests: reasons, gaps, thresholds and config overrides."""

from __future__ import annotations

import copy

import numpy as np
import pytest

from src.packs.finance.validation.gates import (
    DEFAULT_CONFIG,
    evaluate_layers,
    merge_config,
)

pytestmark = pytest.mark.pack("finance")


OWNER_CRITERIA = {
    "L0": {},
    "L1": {
        "min_risk_groups": 30,
        "require_positive_ci": True,
        "min_tail_excess": 0,
        "max_drawdown_limit": 0.25,
    },
    "L2": {
        "pbo_max": 0.25,  # valid range 0..0.5
        "dsr_min": 0.95,
        "n_train_blocks": 4,  # 2N = 8 contiguous blocks
    },
    "L3": {
        "max_depth_participation": 0.10,
        "require_positive_net": True,
    },
    "L4": {
        "max_positions_per_market": 2,
        "max_parallel_positions": 3,
        "max_new_risk_per_position": 0.005,
        "max_total_new_risk": 0.015,
        "one_per_symbol": True,
        "min_closed_trades": 30,
        "rolling_oos_window": 10,
        "require_oos_positive": True,
    },
}


def evaluate_configured(candidate, config=None):
    criteria = copy.deepcopy(OWNER_CRITERIA)
    for layer, overrides in (config or {}).items():
        criteria[layer].update(overrides)
    return evaluate_layers(candidate, criteria)


def make_trades(n: int = 40, **overrides) -> list[dict]:
    trades = []
    for i in range(n):
        trade = {
            "benchmark_return": 0.0,
            "id": f"t{i}",
            "symbol": f"SYM{i}",
            "entry_time": i * 10,  # day index
            "exit_time": i * 10 + 5,
            "holding_days": 5,
            "capital": 10_000,
            "cashflow": 200,
            "fees": 5,
            "fee_source": "actual",
            "slippage": 1,
            "impact": 0,
            "order_size": 100,
            "available_depth": 2000,
            "fill_tiers": [{"quantity": 100, "price": 10.0}],
        }
        trade.update(overrides)
        trades.append(trade)
    return trades


def stable_trials(seed: int = 42, periods: int = 160, n_trials: int = 6):
    rng = np.random.default_rng(seed)
    strong = rng.normal(0.006, 0.008, size=periods).tolist()
    noise = [rng.normal(0.0, 0.01, size=periods).tolist() for _ in range(n_trials - 1)]
    return [strong] + noise


def make_paper(**overrides) -> dict:
    paper = {
        "open_positions": [
            {"symbol": "700.HK", "market": "HK", "new_risk": 0.004},
            {"symbol": "AAPL.US", "market": "US", "new_risk": 0.004},
        ],
        "closed_trades": [0.01] * 30,
        "oos_returns": [0.005 + (i % 3) * 0.001 for i in range(30)],
    }
    paper.update(overrides)
    return paper


def full_candidate() -> dict:
    trials = stable_trials()
    return {
        "id": "candidate-1",
        "data": {
            "source_time": "2026-01-01T09:00:00Z",
            "decision_time": "2026-01-01T10:00:00Z",
            "adjusted_prices": True,
            "calendar_consistent": True,
            "future_fields": [],
        },
        "trades": make_trades(),
        "daily_returns": trials[0],
        "trials": trials,
        "strategy_returns": trials[0],
        "paper": make_paper(),
    }


def test_all_layers_pass_for_clean_candidate() -> None:
    result = evaluate_configured(full_candidate())
    assert result["passed"] is True
    for layer in ("L0", "L1", "L2", "L3", "L4"):
        assert result[layer]["passed"], (layer, result[layer]["reasons"])
        assert result[layer]["reasons"] == []
        assert result[layer]["gaps"] == {}
        assert "metrics" in result[layer]
    assert result["L1"]["metrics"]["risk_groups"] == 40
    assert result["L1"]["metrics"]["bootstrap_ci_lower"] > 0
    assert result["L2"]["metrics"]["pbo"] <= 0.25
    assert result["L2"]["metrics"]["dsr_probability"] >= 0.95
    assert result["L3"]["metrics"]["total_cost"] == pytest.approx(240.0)
    assert result["L4"]["metrics"]["closed_trades"] == 30


# --------------------------------------------------------------------------- L0


@pytest.mark.parametrize(
    "mutate, gap_key",
    [
        (
            lambda d: d.update(
                source_time="2026-01-01T11:00:00Z",
                decision_time="2026-01-01T10:00:00Z",
            ),
            "look_ahead_time",
        ),
        (lambda d: d.update(adjusted_prices=False), "adjusted_prices"),
        (lambda d: d.update(calendar_consistent=False), "calendar_consistent"),
        (lambda d: d.update(future_fields=["close_t+1"]), "future_fields"),
        (
            lambda d: d.setdefault(
                "sources",
                [
                    {
                        "name": "price",
                        "source_time": "2026-01-01T12:00:00Z",
                        "decision_time": "2026-01-01T10:00:00Z",
                    }
                ],
            ),
            "look_ahead_time",
        ),
    ],
)
def test_l0_failures_explain_reason_and_gap(mutate, gap_key) -> None:
    candidate = full_candidate()
    candidate["data"].pop("source_time", None)
    candidate["data"].pop("decision_time", None)
    mutate(candidate["data"])
    result = evaluate_configured(candidate)
    l0 = result["L0"]
    assert not l0["passed"]
    assert gap_key in l0["gaps"]
    assert l0["reasons"]


def test_l0_missing_timestamps_fails() -> None:
    candidate = full_candidate()
    candidate["data"] = {"adjusted_prices": True, "calendar_consistent": True}
    l0 = evaluate_configured(candidate)["L0"]
    assert not l0["passed"]
    assert "timestamps_missing" in l0["gaps"]


# --------------------------------------------------------------------------- L1


def test_l1_min_risk_groups_gap() -> None:
    candidate = full_candidate()
    candidate["trades"] = make_trades(12)
    l1 = evaluate_configured(candidate)["L1"]
    assert not l1["passed"]
    assert l1["gaps"]["min_risk_groups"] == {"actual": 12, "threshold": 30}
    assert "12 < required 30" in l1["reasons"][0]


def test_l1_overlapping_same_symbol_trades_merge() -> None:
    candidate = full_candidate()
    trades = [
        {
            "symbol": "AAA",
            "entry_time": 0,
            "exit_time": 10,
            "capital": 1000,
            "cashflow": 100,
            "fees": 0,
            "slippage": 0,
            "impact": 0,
            "order_size": 1,
            "available_depth": 100,
        },
        {
            "symbol": "AAA",
            "entry_time": 5,
            "exit_time": 15,
            "capital": 1000,
            "cashflow": 100,
            "fees": 0,
            "slippage": 0,
            "impact": 0,
            "order_size": 1,
            "available_depth": 100,
        },
        {
            "symbol": "AAA",
            "entry_time": 20,
            "exit_time": 30,
            "capital": 1000,
            "cashflow": 100,
            "fees": 0,
            "slippage": 0,
            "impact": 0,
            "order_size": 1,
            "available_depth": 100,
        },
        {
            "symbol": "BBB",
            "entry_time": 0,
            "exit_time": 10,
            "capital": 1000,
            "cashflow": 100,
            "fees": 0,
            "slippage": 0,
            "impact": 0,
            "order_size": 1,
            "available_depth": 100,
        },
    ]
    for trade in trades:
        trade["benchmark_return"] = 0.0
    candidate["trades"] = trades
    l1 = evaluate_configured(candidate, {"L1": {"min_risk_groups": 1}})["L1"]
    assert l1["metrics"]["risk_groups"] == 3
    assert l1["metrics"]["grouped_away"] == 1
    assert l1["passed"], l1["reasons"]


def test_l1_negative_edge_fails_ci_and_tail() -> None:
    candidate = full_candidate()
    candidate["daily_returns"] = [-0.01, -0.02] * 20
    candidate["trades"] = make_trades(40, cashflow=0, fees=5, slippage=1)
    l1 = evaluate_configured(candidate)["L1"]
    assert not l1["passed"]
    assert "bootstrap_ci_lower" in l1["gaps"]
    assert "worst_tail_mean" in l1["gaps"]
    assert l1["metrics"]["bootstrap_ci_lower"] < 0


def test_l1_drawdown_limit_and_benchmark() -> None:
    candidate = full_candidate()
    trades = []
    for i in range(40):
        cash = 5000 if i % 2 == 0 else -4000
        trades.append(
            {
                "id": f"t{i}",
                "symbol": f"S{i}",
                "entry_time": i,
                "exit_time": i + 1,
                "holding_days": 1,
                "capital": 10_000,
                "cashflow": cash,
                "fees": 0,
                "fee_source": "actual",
                "slippage": 0,
                "impact": 0,
                "order_size": 1,
                "available_depth": 100,
            }
        )
    candidate["trades"] = trades
    candidate["daily_returns"] = [0.5, -0.4] * 20
    for trade in trades:
        trade["benchmark_return"] = 0.05
    l1 = evaluate_configured(candidate)["L1"]
    assert not l1["passed"]
    assert l1["gaps"]["max_drawdown"]["actual"] > 0.25
    assert "max_drawdown" in l1["gaps"]
    assert l1["gaps"]["worst_tail_mean"]["threshold"] == pytest.approx(0.0)
    # raising limits passes this candidate
    relaxed = evaluate_configured(
        candidate,
        {"L1": {"max_drawdown_limit": 0.99, "min_risk_groups": 10}},
    )["L1"]
    assert "max_drawdown" not in relaxed["gaps"]
    assert "worst_tail_mean" in relaxed["gaps"]  # benchmark independent


def test_l1_missing_benchmark_fails_not_zero() -> None:
    candidate = full_candidate()
    candidate["trades"][0].pop("benchmark_return")
    l1 = evaluate_configured(candidate)["L1"]
    assert not l1["passed"]
    assert "benchmark_missing" in l1["gaps"]
    assert l1["metrics"]["worst_tail_mean"] is None

    candidate["benchmark_return"] = None
    assert "benchmark_missing" in evaluate_configured(candidate)["L1"]["gaps"]


def test_l1_empty_trades_fails() -> None:
    candidate = full_candidate()
    candidate["trades"] = []
    l1 = evaluate_configured(candidate)["L1"]
    assert not l1["passed"]
    assert "trades_missing" in l1["gaps"]


# --------------------------------------------------------------------------- L2


def test_l2_noise_family_fails_pbo_and_dsr() -> None:
    candidate = full_candidate()
    rng = np.random.default_rng(2)
    noise = rng.normal(0.0, 0.01, size=(200, 8)).T.tolist()
    candidate["trials"] = noise
    candidate["strategy_returns"] = noise[0]
    l2 = evaluate_configured(candidate)["L2"]
    assert not l2["passed"]
    assert l2["gaps"]["pbo"]["actual"] > 0.25
    assert l2["gaps"]["pbo"]["threshold"] == 0.25
    assert "pbo" in l2["gaps"]
    assert "dsr" in l2["gaps"]


def test_l2_stable_pbo_but_weak_strategy_fails_dsr_only() -> None:
    candidate = full_candidate()
    rng = np.random.default_rng(1)
    candidate["strategy_returns"] = rng.normal(0.0, 0.01, size=160).tolist()
    l2 = evaluate_configured(candidate)["L2"]
    assert not l2["passed"]
    assert "pbo" not in l2["gaps"]
    assert "dsr" in l2["gaps"]
    assert l2["metrics"]["pbo"] <= 0.25


def test_l2_insufficient_trials_periods_and_bad_config() -> None:
    candidate = full_candidate()
    candidate["trials"] = [stable_trials(n_trials=3)[0]]
    assert "trials_count" in evaluate_configured(candidate)["L2"]["gaps"]

    candidate["trials"] = [stable_trials(periods=6, n_trials=3)[i] for i in range(3)]
    assert "min_periods" in evaluate_configured(candidate)["L2"]["gaps"]

    candidate["trials"] = [[0.01] * 20, [0.02] * 21]
    assert "trials_length_mismatch" in evaluate_configured(candidate)["L2"]["gaps"]

    candidate["trials"] = None
    assert "trials_missing" in evaluate_configured(candidate)["L2"]["gaps"]

    with pytest.raises(ValueError):
        evaluate_configured(full_candidate(), {"L2": {"pbo_max": 1.1}})
    # pbo_max=0.5 is the upper valid bound and passes the stable family
    assert evaluate_configured(full_candidate(), {"L2": {"pbo_max": 0.5}})["L2"][
        "passed"
    ]


# --------------------------------------------------------------------------- L3


def test_l3_missing_fees_fails_but_fee_inputs_estimated() -> None:
    candidate = full_candidate()
    candidate["trades"] = [
        {k: v for k, v in t.items() if k not in ("fees", "fee_source")}
        for t in make_trades(5)
    ]
    l3 = evaluate_configured(candidate)["L3"]
    assert not l3["passed"]
    assert l3["gaps"]["missing_fees"]["actual"] == 5

    for trade in candidate["trades"]:
        trade["fee_inputs"] = {
            "market": "HK",
            "instrument": "stock",
            "side": "buy",
            "price": 100,
            "quantity": 100,
        }
    estimated = evaluate_configured(candidate)["L3"]
    assert estimated["metrics"]["estimated_fee_trades"] == 5
    assert estimated["metrics"]["actual_fee_trades"] == 0
    # 29.28 fee vs 200 cashflow -> still positive
    assert estimated["metrics"]["total_fees"] == pytest.approx(5 * 29.28)
    assert estimated["passed"], estimated["reasons"]


def test_l3_participation_depth_and_fill_tiers() -> None:
    candidate = full_candidate()
    candidate["trades"] = make_trades(5)
    candidate["trades"][0]["order_size"] = 500  # 25% of depth
    l3 = evaluate_configured(candidate)["L3"]
    assert not l3["passed"]
    assert any(key.startswith("participation:") for key in l3["gaps"])

    candidate["trades"] = make_trades(5)
    candidate["trades"][0].pop("available_depth")
    l3 = evaluate_configured(candidate)["L3"]
    assert l3["gaps"]["missing_depth"]["actual"] == 1

    candidate["trades"] = make_trades(5)
    candidate["trades"][0]["fill_tiers"] = [{"quantity": 40, "price": 10.0}]
    l3 = evaluate_configured(candidate)["L3"]
    assert any(key.startswith("fill_tiers:") for key in l3["gaps"])


def test_l3_after_cost_negative_and_paper_marker() -> None:
    candidate = full_candidate()
    candidate["trades"] = make_trades(5, cashflow=1, fees=5, slippage=1)
    l3 = evaluate_configured(candidate)["L3"]
    assert not l3["passed"]
    assert "after_cost_not_positive" in l3["gaps"]
    assert "after_cost_return_not_positive" in l3["gaps"]

    candidate["trades"] = make_trades(5, fee_source="paper")
    l3 = evaluate_configured(candidate)["L3"]
    assert l3["metrics"]["paper_fee_trades"] == 5
    assert l3["metrics"]["actual_fee_trades"] == 0
    assert l3["passed"]


# --------------------------------------------------------------------------- L4


def test_l4_missing_paper_fails() -> None:
    candidate = full_candidate()
    candidate.pop("paper")
    l4 = evaluate_configured(candidate)["L4"]
    assert not l4["passed"]
    assert "paper_missing" in l4["gaps"]


def test_l4_missing_new_risk_fails_not_zero() -> None:
    candidate = full_candidate()
    candidate["paper"] = make_paper(open_positions=[{"symbol": "A", "market": "HK"}])
    l4 = evaluate_configured(candidate)["L4"]
    assert not l4["passed"]
    assert "new_risk_missing:0" in l4["gaps"]
    assert l4["metrics"]["missing_new_risk"] == 1
    assert l4["metrics"]["total_new_risk"] == 0.0


def test_l4_position_limits_and_risk_budget() -> None:
    candidate = full_candidate()
    candidate["paper"] = make_paper(
        open_positions=[
            {"symbol": "A", "market": "HK", "new_risk": 0.004},
            {"symbol": "B", "market": "HK", "new_risk": 0.004},
            {"symbol": "C", "market": "HK", "new_risk": 0.004},
            {"symbol": "D", "market": "US", "new_risk": 0.004},
        ]
    )
    l4 = evaluate_configured(candidate)["L4"]
    assert "market_positions:HK" in l4["gaps"]
    assert "max_parallel_positions" in l4["gaps"]

    candidate["paper"] = make_paper(
        open_positions=[
            {"symbol": "A", "market": "HK", "new_risk": 0.006},
            {"symbol": "A", "market": "HK", "new_risk": 0.005},
            {"symbol": "B", "market": "US", "new_risk": 0.0051},
        ]
    )
    l4 = evaluate_configured(candidate)["L4"]
    assert l4["gaps"]["total_new_risk"]["actual"] == pytest.approx(0.0161)
    assert l4["gaps"]["one_per_symbol"]["actual"] == ["A"]
    assert any(k.startswith("new_risk_per_position:") for k in l4["gaps"])
    # one risk over 0.5% and total over 1.5% with per-market/parallel relaxed
    relaxed = evaluate_configured(
        candidate,
        {
            "L4": {
                "max_positions_per_market": 10,
                "max_parallel_positions": 10,
                "one_per_symbol": False,
            }
        },
    )["L4"]
    assert "one_per_symbol" not in relaxed["gaps"]
    assert "market_positions:HK" not in relaxed["gaps"]
    assert "new_risk_per_position:0" in relaxed["gaps"]
    assert "total_new_risk" in relaxed["gaps"]


def test_l4_closed_trades_and_rolling_oos() -> None:
    candidate = full_candidate()
    candidate["paper"] = make_paper(closed_trades=[0.01] * 29, oos_returns=None)
    candidate["paper"].pop("oos_returns", None)
    l4 = evaluate_configured(candidate)["L4"]
    assert l4["gaps"]["min_closed_trades"]["actual"] == 29

    candidate["paper"] = make_paper(closed_trades=[0.01] * 20 + [-0.05] * 10)
    candidate["paper"].pop("oos_returns", None)
    l4 = evaluate_configured(candidate)["L4"]
    assert not l4["passed"]
    assert "rolling_oos_not_positive" in l4["gaps"]
    assert l4["metrics"]["worst_rolling_oos_mean"] < 0

    candidate["paper"] = make_paper(oos_returns=[0.01] * 30)
    l4 = evaluate_configured(candidate)["L4"]
    assert l4["passed"], l4["reasons"]


# --------------------------------------------------------------------------- config


def test_config_merge_and_validation() -> None:
    cfg = merge_config(
        {"L1": {"min_risk_groups": 5}, "L4": {"max_parallel_positions": 2}}
    )
    assert cfg["L1"]["min_risk_groups"] == 5
    assert cfg["L1"]["confidence"] == 0.95
    assert cfg["L4"]["max_parallel_positions"] == 2
    assert "min_risk_groups" not in DEFAULT_CONFIG["L1"]
    assert DEFAULT_CONFIG["L4"] == {}

    with pytest.raises(ValueError):
        merge_config({"L9": {}})
    with pytest.raises(ValueError):
        merge_config({"L1": {"confidence": 1.5}})
    with pytest.raises(ValueError):
        merge_config({"L1": {"max_drawdown_limit": -0.1}})
    with pytest.raises(ValueError):
        merge_config({"L3": {"max_depth_participation": 0}})
    with pytest.raises(ValueError):
        merge_config({"L2": {"dsr_min": 1.1}})


def test_evaluate_layers_does_not_mutate_candidate() -> None:
    candidate = full_candidate()
    snapshot = copy.deepcopy(candidate)
    evaluate_configured(candidate)
    assert candidate == snapshot


def test_regression_tail_uses_matched_excess_and_zero_depth_is_json_safe():
    import json

    c = full_candidate()
    c["benchmark_return"] = 0.1525
    c["daily_returns"] = [0.1, -0.06, 0.02] * 6
    c["trades"] = make_trades(
        1, cashflow=-106, benchmark_return=-0.02, available_depth=0
    )
    out = evaluate_layers(c)
    assert out["L1"]["metrics"]["worst_tail_mean"] == pytest.approx(0.0088)
    assert out["L1"]["metrics"]["max_drawdown"] == pytest.approx(0.06)
    assert out["L3"]["metrics"]["max_participation"] is None
    json.dumps(out, allow_nan=False)
    assert "min_risk_groups" not in out["L1"]["gaps"]
    assert out["L1"]["measurement_only"]


def test_l4_linked_records_ignore_unsliced_oos():
    candidate = full_candidate()
    candidate["paper"] = make_paper(
        strategy_trial_id="s",
        linked_at="2026-01-02",
        strategy_version="v",
        closed_trades=[
            dict(exit_time=d, version=v, net_return=0.1)
            for d, v in [
                ("2026-01-01", "v"),
                ("2026-01-02", "v"),
                ("2026-01-03", "old"),
            ]
        ],
        oos_returns=[0.1] * 30,
    )
    l4 = evaluate_configured(candidate)["L4"]
    assert (
        l4["gaps"]["min_closed_trades"]["actual"]
        == l4["metrics"]["oos_series_length"]
        == 1
    )

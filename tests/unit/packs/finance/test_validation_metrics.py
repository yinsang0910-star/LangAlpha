"""Synthetic, seed-reproducible tests for bootstrap CI, drawdown, PBO and DSR."""

from __future__ import annotations

import numpy as np
import pytest

from src.packs.finance.validation.metrics import (
    block_bootstrap_ci,
    deflated_sharpe_ratio,
    max_drawdown,
    mean_return,
    pbo_cscv,
    sharpe_ratio,
    worst_tail_mean,
)

pytestmark = pytest.mark.pack("finance")


def test_mean_and_sharpe() -> None:
    returns = [0.01, 0.02, -0.01, 0.02]
    assert mean_return(returns) == pytest.approx(0.01)
    assert sharpe_ratio([0.01, 0.01, 0.01]) == 0.0  # zero variance guarded
    assert sharpe_ratio([0.01, 0.02], periods_per_year=252) == pytest.approx(
        sharpe_ratio([0.01, 0.02]) * np.sqrt(252)
    )


def test_block_bootstrap_stable_advantage_positive_lower() -> None:
    rng = np.random.default_rng(42)
    returns = rng.normal(0.005, 0.01, size=80)
    ci = block_bootstrap_ci(
        returns, block_length=5, n_resamples=5000, confidence=0.95, seed=7
    )
    assert ci.lower > 0
    assert ci.lower < ci.mean < ci.upper
    assert ci.block_length == 5
    assert ci.n_resamples == 5000


def test_block_bootstrap_no_edge_lower_not_positive() -> None:
    rng = np.random.default_rng(1)
    returns = rng.normal(0.0, 0.01, size=80)
    ci = block_bootstrap_ci(
        returns, block_length=5, n_resamples=5000, confidence=0.95, seed=7
    )
    assert ci.lower < 0 and ci.upper > 0


def test_block_bootstrap_constant_and_reproducible() -> None:
    constant = [0.01] * 40
    ci = block_bootstrap_ci(constant, block_length=3, n_resamples=1000, seed=3)
    assert ci.lower == pytest.approx(0.01)
    assert ci.upper == pytest.approx(0.01)
    rng = np.random.default_rng(9)
    data = rng.normal(0.002, 0.01, 50)
    a = block_bootstrap_ci(data, block_length=4, seed=11)
    b = block_bootstrap_ci(data, block_length=4, seed=11)
    assert a == b
    # block length capped at sample length
    capped = block_bootstrap_ci(data, block_length=999, n_resamples=100, seed=1)
    assert capped.block_length == 50
    one_sided = block_bootstrap_ci(data, block_length=4, seed=11, two_sided=False)
    assert one_sided.lower >= a.lower


def test_max_drawdown_peak_to_trough() -> None:
    assert max_drawdown([-0.1, 0.05, 0.05]) == pytest.approx(0.1)
    # 1 -> 1.1 -> 0.88: drawdown 1 - 0.88/1.1 = 0.2
    assert max_drawdown([0.1, -0.2, 0.05]) == pytest.approx(0.2)
    assert max_drawdown([0.01, 0.02, 0.03]) == 0.0


def test_worst_tail_mean() -> None:
    returns = [0.1] * 19 + [-0.5]
    assert worst_tail_mean(returns, 0.05) == pytest.approx(-0.5)
    vals = np.arange(1, 101, dtype=float)
    assert worst_tail_mean(vals, 0.05) == pytest.approx(np.mean([1, 2, 3, 4, 5]))


def _stable_family(seed: int = 42, periods: int = 160, trials: int = 6):
    rng = np.random.default_rng(seed)
    strong = rng.normal(0.006, 0.008, size=periods)
    noise = [rng.normal(0.0, 0.01, size=periods) for _ in range(trials - 1)]
    series = [strong] + noise
    return np.column_stack(series)


def test_pbo_stable_family_passes() -> None:
    matrix = _stable_family()
    result = pbo_cscv(matrix, n_train_blocks=4)
    assert result.n_splits == 70  # C(8, 4)
    assert result.n_trials == 6
    assert result.pbo == 0.0
    assert result.pbo <= 0.25


def test_pbo_noise_family_fails() -> None:
    rng = np.random.default_rng(2)
    noise = rng.normal(0.0, 0.01, size=(200, 8))
    result = pbo_cscv(noise, n_train_blocks=4)
    assert result.pbo > 0.25
    assert result.pbo <= 1.0


def test_pbo_validation_errors() -> None:
    with pytest.raises(ValueError):
        pbo_cscv(np.zeros((20, 1)))
    with pytest.raises(ValueError):
        pbo_cscv(np.zeros((5, 4)), n_train_blocks=4)
    with pytest.raises(ValueError):
        pbo_cscv(np.zeros((20, 4, 2)))  # type: ignore[arg-type]


def test_dsr_strong_strategy_passes_95_percent() -> None:
    rng = np.random.default_rng(42)
    returns = rng.normal(0.004, 0.01, size=500)
    result = deflated_sharpe_ratio(returns, n_trials=10)
    assert result.probability >= 0.95
    assert result.sharpe > result.expected_max_sharpe
    assert result.n_trials == 10
    assert result.periods == 500


def test_dsr_weak_or_noisy_family_fails() -> None:
    rng = np.random.default_rng(1)
    weak = deflated_sharpe_ratio(rng.normal(0.0, 0.01, size=60), n_trials=50)
    assert weak.probability < 0.95
    # more trials -> higher expected max Sharpe -> lower probability
    returns = np.random.default_rng(3).normal(0.002, 0.01, size=120)
    few = deflated_sharpe_ratio(returns, n_trials=2)
    many = deflated_sharpe_ratio(returns, n_trials=200)
    assert many.expected_max_sharpe > few.expected_max_sharpe
    assert many.probability < few.probability


def test_dsr_skew_kurtosis_and_trial_sharpes_used() -> None:
    rng = np.random.default_rng(5)
    returns = rng.normal(0.003, 0.01, size=300)
    returns[0] = -0.2  # negative skew, fat tail
    result = deflated_sharpe_ratio(returns, n_trials=5)
    assert result.skew < 0
    assert result.kurtosis > 3
    # wide dispersion in trial sharpes raises expected max Sharpe
    narrow = deflated_sharpe_ratio(
        returns, n_trials=5, trial_sharpes=[0.1, 0.11, 0.12, 0.13, 0.14]
    )
    wide = deflated_sharpe_ratio(
        returns, n_trials=5, trial_sharpes=[-0.5, 0.0, 0.5, 1.0, 1.5]
    )
    assert wide.expected_max_sharpe > narrow.expected_max_sharpe
    assert wide.probability < narrow.probability
    with pytest.raises(ValueError):
        deflated_sharpe_ratio([0.01, 0.02], n_trials=1)


def test_regression_equivalent_trials_are_one_column():
    matrix = np.arange(10.0)[:, None] * np.ones((1, 2))
    with pytest.raises(ValueError, match="distinct"):
        pbo_cscv(matrix)
    x = np.array([[1, 1, 2], [2, 2, 0], [0, 1, 2], [1, 2, 3]])
    assert (
        pbo_cscv(x, n_train_blocks=1).pbo == pbo_cscv(x[:, ::-1], n_train_blocks=1).pbo
    )


def test_champion_at_odd_median_receives_half_credit():
    # The first and second columns exchange first and second place across halves.
    matrix = [[2, 1, -1], [3, 2, 0], [1, 2, -1], [2, 3, 0]]
    assert pbo_cscv(matrix, n_train_blocks=1).pbo == 0.5

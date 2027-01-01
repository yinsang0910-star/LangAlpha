"""Statistical metrics for the five-layer validation engine.

统计指标：净期望、分块自助置信下界、最大回撤、最差尾部均值、PBO(CSCV)、DSR、夏普。
Pure functions over sequences of periodic net returns (one value per period).
No config constants here; thresholds live in :mod:`gates`.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
from numpy.typing import ArrayLike

_EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()


@dataclass(frozen=True)
class BootstrapCI:
    """Block-bootstrap confidence interval for the mean return / 均值置信区间."""

    mean: float
    lower: float
    upper: float
    confidence: float
    n_resamples: int
    block_length: int
    statistic: str = "mean"


@dataclass(frozen=True)
class PboResult:
    """Probability of backtest overfitting via CSCV / CSCV 过拟合概率."""

    pbo: float
    n_splits: int
    n_trials: int
    n_periods: int
    n_train_blocks: int


@dataclass(frozen=True)
class DeflatedSharpe:
    """Deflated Sharpe ratio / 校正偏度、峰度与试验数后的夏普."""

    probability: float
    sharpe: float
    expected_max_sharpe: float
    n_trials: int
    periods: int
    skew: float
    kurtosis: float


def _as_1d(returns: ArrayLike) -> np.ndarray:
    arr = np.asarray(returns, dtype=float).ravel()
    if arr.size == 0:
        raise ValueError("returns must not be empty")
    if not np.all(np.isfinite(arr)):
        raise ValueError("returns must be finite")
    return arr


def mean_return(returns: ArrayLike) -> float:
    """Mean periodic net return / 净期望（每期均值）."""
    return float(np.mean(_as_1d(returns)))


def sharpe_ratio(returns: ArrayLike, periods_per_year: float | None = None) -> float:
    """Sample Sharpe (ddof=1); annualised when periods_per_year is given.

    样本夏普；标准差为 0 时返回 0.0 以免 NaN 传播。
    """
    arr = _as_1d(returns)
    if arr.size < 2:
        return 0.0
    std = float(np.std(arr, ddof=1))
    if std == 0.0:
        return 0.0
    sr = float(np.mean(arr)) / std
    if periods_per_year:
        sr *= math.sqrt(periods_per_year)
    return sr


def block_bootstrap_ci(
    returns: ArrayLike,
    *,
    block_length: int = 1,
    confidence: float = 0.95,
    n_resamples: int = 10_000,
    seed: int = 0,
    two_sided: bool = True,
) -> BootstrapCI:
    """Moving-block bootstrap confidence interval of the mean.

    连续交易日分块自助（块长 = 持有期中位数），返回均值置信区间。
    ``two_sided=True`` gives a ``confidence`` interval (lower = (1-c)/2
    quantile); ``False`` gives a one-sided lower bound (lower = 1-c quantile).
    """
    arr = _as_1d(returns)
    n = arr.size
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in (0, 1)")
    if n_resamples < 1:
        raise ValueError("n_resamples must be >= 1")
    if block_length < 1:
        raise ValueError("block_length must be >= 1")
    block = min(int(block_length), n)
    n_blocks = math.ceil(n / block)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n - block + 1, size=(n_resamples, n_blocks))
    offsets = np.arange(block)
    idx = (starts[:, :, None] + offsets).reshape(n_resamples, n_blocks * block)[:, :n]
    means = arr[idx].mean(axis=1)
    alpha = 1.0 - confidence
    lower_q = alpha / 2.0 if two_sided else alpha
    upper_q = 1.0 - alpha / 2.0 if two_sided else 1.0
    lower = float(np.quantile(means, lower_q))
    upper = (
        float(np.quantile(means, upper_q))
        if two_sided
        else float(np.quantile(means, upper_q))
    )
    return BootstrapCI(
        mean=float(np.mean(arr)),
        lower=lower,
        upper=upper,
        confidence=confidence,
        n_resamples=n_resamples,
        block_length=block,
    )


def max_drawdown(returns: ArrayLike) -> float:
    """Maximum peak-to-trough drawdown as a positive fraction / 最大回撤（正数）."""
    arr = _as_1d(returns)
    equity = np.cumprod(1.0 + arr)
    peaks = np.maximum.accumulate(np.concatenate(([1.0], equity)))[1:]
    if peaks.size == 0:
        return 0.0
    dd = 1.0 - equity / peaks
    return float(max(0.0, float(np.max(dd))))


def worst_tail_mean(returns: ArrayLike, fraction: float = 0.05) -> float:
    """Mean of the worst ``fraction`` of returns (at least one) / 最差尾部均值."""
    arr = _as_1d(returns)
    if not 0 < fraction <= 1:
        raise ValueError("fraction must be in (0, 1]")
    k = max(1, math.ceil(arr.size * fraction))
    return float(np.mean(np.sort(arr)[:k]))


def pbo_cscv(
    trial_returns: ArrayLike,
    *,
    n_train_blocks: int = 4,
) -> PboResult:
    """Probability of backtest overfitting (Bailey et al. CSCV).

    ``trial_returns`` is a (periods x trials) matrix covering the *whole* trial
    family, successful and failed trials included. The timeline is cut into
    2N contiguous blocks; each subset of N blocks trains, the complement
    tests. For every split the training champion's test rank is recorded
    (1 = best); PBO is the share of splits where that rank is below the median (half credit at the median)
    (worse than the median trial out of sample). PBO ranges from zero to one.
    """
    matrix = np.asarray(trial_returns, dtype=float)
    if matrix.ndim != 2:
        raise ValueError("trial_returns must be a 2D (periods x trials) matrix")
    n_periods, n_trials = matrix.shape
    if n_trials < 2:
        raise ValueError("need at least 2 trials")
    if n_train_blocks < 1:
        raise ValueError("n_train_blocks must be >= 1")
    n_splits = 2 * n_train_blocks
    if n_periods < n_splits:
        raise ValueError(
            f"need at least {n_splits} periods for {n_splits} blocks, got {n_periods}"
        )
    if not np.all(np.isfinite(matrix)):
        raise ValueError("trial_returns must be finite")
    matrix = np.unique(matrix, axis=1)
    n_trials = matrix.shape[1]
    if n_trials < 2:
        raise ValueError("need at least 2 distinct trial series")
    bounds = [int(round(i * n_periods / n_splits)) for i in range(n_splits + 1)]
    mu = matrix.mean(axis=0)
    delta = matrix - mu
    blocks = [slice(start, end) for start, end in itertools.pairwise(bounds)]
    lengths = np.diff(bounds)
    s1 = np.array([delta[b].sum(axis=0) for b in blocks])
    s2 = np.array([np.einsum("ij,ij->j", delta[b], delta[b]) for b in blocks])
    minima = np.array([matrix[b].min(axis=0) for b in blocks])
    maxima = np.array([matrix[b].max(axis=0) for b in blocks])
    total_s1, total_s2 = s1.sum(axis=0), s2.sum(axis=0)

    # Exactly one side of each complementary pair contains block zero.
    total = math.comb(n_splits, n_train_blocks)
    pairs = itertools.islice(
        itertools.combinations(range(n_splits), n_train_blocks), total // 2
    )
    below_median = 0.0
    for batch in itertools.batched(pairs, 512):
        train = np.asarray(batch)
        mask = np.ones((len(batch), n_splits), dtype=bool)
        np.put_along_axis(mask, train, False, axis=1)
        test = np.nonzero(mask)[1].reshape(train.shape)
        n = lengths[train].sum(axis=1, keepdims=True)
        tr_s1, tr_s2 = s1[train].sum(axis=1), s2[train].sum(axis=1)
        left = _subset_sharpe(
            n, tr_s1, tr_s2, mu, minima[train].min(axis=1), maxima[train].max(axis=1)
        )
        right = _subset_sharpe(
            n_periods - n,
            total_s1 - tr_s1,
            total_s2 - tr_s2,
            mu,
            minima[test].min(axis=1),
            maxima[test].max(axis=1),
        )
        for train_perf, test_perf in ((left, right), (right, left)):
            champions = train_perf == train_perf.max(axis=1, keepdims=True)
            rows, cols = np.nonzero(champions)
            scores = test_perf[rows, cols, None]
            rivals = test_perf[rows]
            # Midrank is below median iff more rivals beat the champion than lose.
            better = np.count_nonzero(rivals > scores, axis=1)
            worse = np.count_nonzero(rivals < scores, axis=1)
            credit = (better > worse) + 0.5 * (better == worse)
            below_median += float((credit / champions.sum(axis=1)[rows]).sum())
    return PboResult(
        pbo=below_median / total if total else 0.0,
        n_splits=total,
        n_trials=n_trials,
        n_periods=n_periods,
        n_train_blocks=n_train_blocks,
    )


def _subset_sharpe(
    n: int | np.ndarray,
    s1: np.ndarray,
    s2: np.ndarray,
    mu: np.ndarray,
    col_min: np.ndarray,
    col_max: np.ndarray,
) -> np.ndarray:
    """Recover sample Sharpe from centered sums, one subset per row."""
    if np.all(n <= 1):
        return np.zeros_like(s1)
    mean = mu + s1 / n
    var = (s2 - s1 * s1 / n) / (n - 1)
    std = np.sqrt(np.maximum(var, 0.0))
    return np.divide(
        mean, std, out=np.zeros_like(mean), where=(col_max != col_min) & (std > 0)
    )


def _column_sharpe(rows: np.ndarray) -> np.ndarray:
    mean = rows.mean(axis=0)
    std = rows.std(axis=0, ddof=1) if rows.shape[0] > 1 else np.zeros(rows.shape[1])
    out = np.zeros_like(mean)
    nz = std > 0
    out[nz] = mean[nz] / std[nz]
    return out


def deflated_sharpe_ratio(
    returns: ArrayLike,
    *,
    n_trials: int,
    trial_sharpes: ArrayLike | None = None,
    sr_variance: float | None = None,
    benchmark_sharpe: float | None = None,
) -> DeflatedSharpe:
    """Deflated Sharpe ratio (Bailey & Lopez de Prado, 2014).

    Returns the probability that the strategy's true Sharpe exceeds the
    expected maximum Sharpe of ``n_trials`` independent trials, adjusted for
    return skew, kurtosis and the effective number of trials. Sharpe values
    are per period (not annualised).
    """
    arr = _as_1d(returns)
    t = arr.size
    if t < 3:
        raise ValueError("need at least 3 returns for DSR")
    if n_trials < 1:
        raise ValueError("n_trials must be >= 1")
    mean = float(np.mean(arr))
    centred = arr - mean
    m2 = float(np.mean(centred**2))
    if m2 == 0.0:
        sr = 0.0
        skew = 0.0
        kurt = 3.0
    else:
        std = math.sqrt(float(np.sum(centred**2)) / (t - 1))
        sr = mean / std
        skew = float(np.mean(centred**3)) / m2**1.5
        kurt = float(np.mean(centred**4)) / m2**2
    if benchmark_sharpe is not None:
        sr0 = float(benchmark_sharpe)
    elif n_trials == 1:
        sr0 = 0.0
    else:
        if trial_sharpes is not None:
            ts = np.asarray(trial_sharpes, dtype=float).ravel()
            var_sr = float(np.var(ts, ddof=1)) if ts.size >= 2 else 0.0
        elif sr_variance is not None:
            var_sr = float(sr_variance)
        else:
            var_sr = 1.0 / max(t - 1, 1)
        z1 = _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
        z2 = _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
        sr0 = math.sqrt(max(var_sr, 0.0)) * (
            (1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2
        )
    denom = math.sqrt(max(1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr**2, 1e-12))
    z = (sr - sr0) * math.sqrt(t - 1) / denom
    prob = 0.5 * math.erfc(-z / math.sqrt(2.0))
    return DeflatedSharpe(
        probability=prob,
        sharpe=sr,
        expected_max_sharpe=sr0,
        n_trials=n_trials,
        periods=t,
        skew=skew,
        kurtosis=kurt,
    )

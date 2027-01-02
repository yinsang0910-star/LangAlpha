"""Five-layer validation gates: L0 data -> L1 stats -> L2 overfit -> L3 cost -> L4 paper.

五层验证引擎的“判官”：输入通用 candidate dict 与可覆盖 config，逐层返回
``{"passed": bool, "reasons": [...], "metrics": {...}, "gaps": {...}}``。

DEFAULT_CONFIG holds numerical settings only. Business decisions require explicit
criteria in the owner's validation:gates asset. Unconfigured layers only measure.

Candidate schema (all keys optional unless noted; unknown keys ignored):

``candidate = {``
  ``"id": str,``
  ``"data": {                      # L0 data point-in-time``
    ``"source_time": ISO8601 | date, "decision_time": ISO8601 | date,``
    ``"adjusted_prices": bool, "calendar_consistent": bool,``
    ``"future_fields": [str, ...],``
    ``"sources": [{"name", "source_time", "decision_time"}, ...],``
  ``},``
  ``"trades": [                    # L1 / L3 (one dict per fill/position)``
    ``{``
      ``"id", "symbol", "entry_time", "exit_time",   # ISO date or day index``
      ``"holding_days": number, "benchmark_return": number, # same venue/currency and fill interval``
      ``"capital": number, "cashflow": number,       # gross cashflow (血)``
      ``"fees", "fee_source": "actual"|"estimated"|"paper",``
      ``"fee_inputs": {market, instrument, side, price, quantity, ...},``
      ``"slippage", "impact",``
      ``"order_size", "available_depth", "fill_tiers": [{"quantity", "price"}],``
    ``}, ...``
  ``],``
  ``"daily_returns": [number, ...], # portfolio close-to-close net returns for L1``
  ``"trials": [[period_returns, ...], ...],  # L2 whole family, failures included``
  ``"strategy_returns": [ ... ],   # L2 DSR series (defaults to last trial)``
  ``"paper": {                     # L4 simulated trial``
    ``"open_positions": [{"symbol", "market", "new_risk"}, ...],``
    ``"closed_trades": [number | {"net_return": number}, ...],``
    ``"oos_returns": [number, ...]  # rolling out-of-sample revalidation``
  ``},``
``}``

A trade with no ``fees`` and no ``fee_inputs`` fails L3; fees computed from
``fee_inputs`` are marked ``estimated``. ``fee_source="actual"`` marks 实收.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

import numpy as np

from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    FeeSchedule,
    compute_fee,
)
from src.packs.finance.validation.metrics import (
    block_bootstrap_ci,
    deflated_sharpe_ratio,
    max_drawdown,
    pbo_cscv,
    worst_tail_mean,
)

DEFAULT_CONFIG: dict[str, dict[str, Any]] = {
    "L0": {},
    "L1": {
        "bootstrap_resamples": 10_000,
        "confidence": 0.95,
        "two_sided_ci": True,
        "worst_tail_fraction": 0.05,
        "seed": 0,
    },
    "L2": {"n_train_blocks": 4},
    "L3": {},
    "L4": {},
}
_CRITERIA = {
    "L0": set(),
    "L1": {
        "min_risk_groups",
        "max_drawdown_limit",
        "require_positive_ci",
        "min_tail_excess",
    },
    "L2": {"pbo_max", "dsr_min"},
    "L3": {"max_depth_participation", "require_positive_net"},
    "L4": {
        "max_positions_per_market",
        "max_parallel_positions",
        "max_new_risk_per_position",
        "max_total_new_risk",
        "one_per_symbol",
        "min_closed_trades",
        "rolling_oos_window",
        "require_oos_positive",
    },
}


def merge_config(config: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Deep-merge caller overrides onto defaults / 合并默认配置与覆盖项."""
    merged = {layer: dict(values) for layer, values in DEFAULT_CONFIG.items()}
    if config:
        for layer, values in config.items():
            if layer not in merged:
                raise ValueError(f"unknown validation layer: {layer!r}")
            if not isinstance(values, Mapping):
                raise ValueError(f"config for {layer} must be a mapping")
            unknown = set(values) - set(merged[layer]) - _CRITERIA[layer]
            if unknown:
                raise ValueError(f"unknown {layer} criteria: {sorted(unknown)}")
            for key, value in values.items():
                if key.startswith("require_") or key in (
                    "one_per_symbol",
                    "two_sided_ci",
                ):
                    if not isinstance(value, bool):
                        raise ValueError(f"{layer}.{key} must be boolean")
                elif (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise ValueError(f"{layer}.{key} must be finite")
                if key in {
                    "min_risk_groups",
                    "bootstrap_resamples",
                    "seed",
                    "n_train_blocks",
                    "max_positions_per_market",
                    "max_parallel_positions",
                    "min_closed_trades",
                    "rolling_oos_window",
                } and (not isinstance(value, int) or value < 0):
                    raise ValueError(f"{layer}.{key} must be a nonnegative integer")
            merged[layer].update(values)
    _validate_config(merged)
    return merged


def _validate_config(cfg: dict[str, dict[str, Any]]) -> None:
    l1, l2 = cfg["L1"], cfg["L2"]
    if not 0 < float(l1["confidence"]) < 1:
        raise ValueError("L1.confidence must be in (0, 1)")
    if int(l1["bootstrap_resamples"]) < 1:
        raise ValueError("L1.bootstrap_resamples must be >= 1")
    if "min_risk_groups" in l1 and (int(l1["min_risk_groups"]) < 1):
        raise ValueError("L1.min_risk_groups must be >= 1")
    if not 0 < float(l1["worst_tail_fraction"]) <= 1:
        raise ValueError("L1.worst_tail_fraction must be in (0, 1]")
    if "max_drawdown_limit" in l1 and (float(l1["max_drawdown_limit"]) < 0):
        raise ValueError("L1.max_drawdown_limit must be >= 0")
    if "pbo_max" in l2 and (not 0 <= float(l2["pbo_max"]) <= 1):
        raise ValueError("L2.pbo_max must be in [0, 1]")
    if "dsr_min" in l2 and (not 0 <= float(l2["dsr_min"]) <= 1):
        raise ValueError("L2.dsr_min must be in [0, 1]")
    if int(l2["n_train_blocks"]) < 1:
        raise ValueError("L2.n_train_blocks must be >= 1")
    l3 = cfg["L3"]
    if "max_depth_participation" in l3 and (
        not 0 < float(l3["max_depth_participation"]) <= 1
    ):
        raise ValueError("L3.max_depth_participation must be in (0, 1]")
    l4 = cfg["L4"]
    if l4.get("require_oos_positive") and "rolling_oos_window" not in l4:
        raise ValueError("L4.rolling_oos_window required for rolling OOS")
    for key in (
        "max_positions_per_market",
        "max_parallel_positions",
        "max_new_risk_per_position",
        "max_total_new_risk",
    ):
        if key in l4 and l4[key] < 0:
            raise ValueError(f"L4.{key} must be nonnegative")
    if "min_closed_trades" in l4 and (int(l4["min_closed_trades"]) < 1):
        raise ValueError("L4.min_closed_trades must be >= 1")
    if "rolling_oos_window" in l4 and (int(l4["rolling_oos_window"]) < 1):
        raise ValueError("L4.rolling_oos_window must be >= 1")


def _parse_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _day(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    dt = _parse_time(value)
    return dt.timestamp() / 86400.0 if dt is not None else None


def _num(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    return float(value)


def _fail(
    gaps: dict[str, dict[str, Any]],
    reasons: list[str],
    key: str,
    actual: Any,
    threshold: Any,
    message: str,
) -> None:
    gaps[key] = {"actual": actual, "threshold": threshold}
    reasons.append(message)


# --------------------------------------------------------------------------- L0


def _gate_l0(candidate: Mapping[str, Any], _cfg: Mapping[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    gaps: dict[str, dict[str, Any]] = {}
    data = candidate.get("data") or {}
    sources = list(data.get("sources") or [])
    metrics: dict[str, Any] = {"sources_checked": 0}

    if data.get("source_time") is not None or data.get("decision_time") is not None:
        sources.append(
            {
                "name": "top_level",
                "source_time": data.get("source_time"),
                "decision_time": data.get("decision_time"),
            }
        )
    if not sources:
        _fail(
            gaps,
            reasons,
            "timestamps_missing",
            None,
            "source_time<=decision_time",
            "L0: no source_time/decision_time or sources provided",
        )

    latest_breach = None
    for src in sources:
        name = src.get("name", "source")
        st_raw = src.get("source_time")
        dt_raw = src.get("decision_time") or data.get("decision_time")
        st, dt = _parse_time(st_raw), _parse_time(dt_raw)
        metrics["sources_checked"] += 1
        if st is None or dt is None:
            _fail(
                gaps,
                reasons,
                f"timestamp_unparseable:{name}",
                str(st_raw),
                "ISO8601/date",
                f"L0: source {name!r} has missing/unparseable timestamp",
            )
            continue
        if st > dt:
            latest_breach = (
                max(latest_breach, (st - dt).total_seconds())
                if latest_breach
                else (st - dt).total_seconds()
            )
    if latest_breach:
        _fail(
            gaps,
            reasons,
            "look_ahead_time",
            latest_breach,
            0.0,
            f"L0: source_time > decision_time by up to {latest_breach:.0f}s (look-ahead)",
        )

    if data.get("adjusted_prices") is not True:
        _fail(
            gaps,
            reasons,
            "adjusted_prices",
            data.get("adjusted_prices"),
            True,
            "L0: prices must be adjusted consistently (adjusted_prices != true)",
        )
    if data.get("calendar_consistent") is not True:
        _fail(
            gaps,
            reasons,
            "calendar_consistent",
            data.get("calendar_consistent"),
            True,
            "L0: trading calendar must match the market (calendar_consistent != true)",
        )
    future = list(data.get("future_fields") or [])
    metrics["future_fields"] = future
    if future:
        _fail(
            gaps,
            reasons,
            "future_fields",
            future,
            [],
            f"L0: future fields present: {future}",
        )
    return _result(gaps, reasons, metrics)


# --------------------------------------------------------------------------- trades


def _resolve_fees(
    trade: Mapping[str, Any], schedule: FeeSchedule
) -> tuple[float | None, str | None]:
    """Return (fees, fee_source) / 解析费用，缺失时按费率表估算并标记."""
    if trade.get("fees") is not None:
        source = trade.get("fee_source") or "estimated"
        amount = float(trade["fees"])
        if not math.isfinite(amount) or amount < 0:
            return None, None
        return amount, str(source)
    inputs = trade.get("fee_inputs")
    if isinstance(inputs, Mapping):
        breakdown = compute_fee(schedule, mode=FeeMode.ESTIMATED, **inputs)
        return float(breakdown.total), FeeMode.ESTIMATED.value
    return None, None


def _trade_pnl(trade: Mapping[str, Any], schedule: FeeSchedule) -> dict[str, Any]:
    fees, source = _resolve_fees(trade, schedule)
    fees_v = fees or 0.0
    slippage = _num(trade.get("slippage"))
    impact = _num(trade.get("impact"))
    cashflow = _num(trade.get("cashflow"))
    capital = _num(trade.get("capital"))
    net_pnl = cashflow - fees_v - slippage - impact
    net_return = net_pnl / capital if capital > 0 else math.nan
    return {
        "fees": fees_v,
        "fee_resolved": fees is not None,
        "fee_source": source,
        "slippage": slippage,
        "impact": impact,
        "cashflow": cashflow,
        "capital": capital,
        "net_pnl": net_pnl,
        "net_return": net_return,
    }


def _build_risk_groups(
    trades: Sequence[Mapping[str, Any]], schedule: FeeSchedule
) -> list[dict[str, Any]]:
    """Merge overlapping same-symbol trades into risk groups / 合并同标的重叠风险组."""
    rows: list[dict[str, Any]] = []
    for idx, trade in enumerate(trades):
        entry = _day(trade.get("entry_time", trade.get("entry_day")))
        exit_ = _day(trade.get("exit_time", trade.get("exit_day")))
        if entry is None and exit_ is not None:
            entry = exit_
        if exit_ is None and entry is not None:
            exit_ = entry
        rows.append(
            {
                "idx": idx,
                "symbol": trade.get("symbol") or f"__trade_{idx}",
                "entry": entry,
                "exit": exit_,
                "pnl": _trade_pnl(trade, schedule),
                "holding_days": trade.get("holding_days"),
                "benchmark": trade.get("benchmark_return"),
                "entry_index": trade.get("entry_index", entry),
                "exit_index": trade.get("exit_index", exit_),
            }
        )
    rows.sort(
        key=lambda r: (
            str(r["symbol"]),
            r["entry"] if r["entry"] is not None else float("inf"),
            r["idx"],
        )
    )
    groups: list[dict[str, Any]] = []
    for row in rows:
        if groups:
            g = groups[-1]
            same_symbol = g["symbol"] == row["symbol"]
            timed = (
                g["entry"] is not None
                and g["exit"] is not None
                and row["entry"] is not None
                and row["exit"] is not None
            )
            overlaps = timed and row["entry"] <= g["exit"] and row["exit"] >= g["entry"]
            if same_symbol and overlaps:
                g["rows"].append(row)
                g["exit"] = max(g["exit"], row["exit"])
                continue
        groups.append(
            {
                "symbol": row["symbol"],
                "entry": row["entry"],
                "exit": row["exit"],
                "rows": [row],
            }
        )
    out: list[dict[str, Any]] = []
    for g in groups:
        capital = sum(r["pnl"]["capital"] for r in g["rows"])
        net_pnl = sum(r["pnl"]["net_pnl"] for r in g["rows"])
        holding = [
            float(r["holding_days"]) for r in g["rows"] if r["holding_days"] is not None
        ]
        if not holding and g["entry"] is not None and g["exit"] is not None:
            holding = [max(1.0, g["exit"] - g["entry"])]
        if len(g["rows"]) > 1:
            holding = [
                max(r["exit_index"] for r in g["rows"])
                - min(r["entry_index"] for r in g["rows"])
            ]
        benchmark = None
        if capital > 0 and all(
            type(r["benchmark"]) in (int, float) and math.isfinite(r["benchmark"])
            for r in g["rows"]
        ):
            benchmark = (
                sum(r["pnl"]["capital"] * r["benchmark"] for r in g["rows"]) / capital
            )
        out.append(
            {
                "benchmark": benchmark,
                "symbol": g["symbol"],
                "entry": g["entry"],
                "exit": g["exit"],
                "capital": capital,
                "net_pnl": net_pnl,
                "net_return": net_pnl / capital if capital > 0 else math.nan,
                "holding_days": max(holding) if holding else None,
                "size": len(g["rows"]),
            }
        )
    if all(g["exit"] is not None for g in out):
        out.sort(key=lambda g: g["exit"])
    return out


# --------------------------------------------------------------------------- L1


def _gate_l1(
    candidate: Mapping[str, Any], cfg: Mapping[str, Any], schedule: FeeSchedule
) -> dict[str, Any]:
    reasons: list[str] = []
    gaps: dict[str, dict[str, Any]] = {}
    trades = list(candidate.get("trades") or [])
    metrics: dict[str, Any] = {"trades": len(trades)}
    if not trades:
        _fail(
            gaps,
            reasons,
            "trades_missing",
            0,
            cfg.get("min_risk_groups"),
            "L1: no trades provided",
        )
        return _result(gaps, reasons, metrics)
    if any(_resolve_fees(trade, schedule)[0] is None for trade in trades):
        _fail(
            gaps,
            reasons,
            "missing_fees",
            None,
            None,
            "L1: missing costs, net excess unavailable",
        )
        return _result(gaps, reasons, metrics)
    groups = _build_risk_groups(trades, schedule)
    returns: list[float] = []
    invalid_capital = 0
    for g in groups:
        if g["capital"] <= 0 or not math.isfinite(g["net_return"]):
            invalid_capital += 1
        else:
            returns.append(g["net_return"])
    metrics["risk_groups"] = len(groups)
    metrics["grouped_away"] = len(trades) - len(groups)
    metrics["net_expectancy"] = float(np.mean(returns)) if returns else None
    if invalid_capital:
        _fail(
            gaps,
            reasons,
            "invalid_capital",
            invalid_capital,
            0,
            f"L1: {invalid_capital} risk group(s) have non-positive capital",
        )

    min_groups = cfg.get("min_risk_groups")
    if min_groups is not None and len(returns) < min_groups:
        _fail(
            gaps,
            reasons,
            "min_risk_groups",
            len(returns),
            min_groups,
            f"L1: risk groups {len(returns)} < required {min_groups} (screen only)",
        )
    if not returns:
        return _result(gaps, reasons, metrics)

    holding_values = [
        float(g["holding_days"]) for g in groups if g["holding_days"] is not None
    ]
    if not holding_values:
        holding_values = [
            float(t["holding_days"])
            for t in trades
            if t.get("holding_days") is not None
        ]
    block_length = (
        max(1, int(round(statistics.median(holding_values)))) if holding_values else 1
    )
    daily = list(candidate.get("daily_returns") or [])
    block = min(block_length, len(daily))
    metrics.update(
        block_length=block,
        daily_periods=len(daily),
        complete_blocks=len(daily) // block if block else 0,
        max_drawdown=max_drawdown(daily) if daily else None,
    )
    if len(daily) <= block:
        _fail(
            gaps,
            reasons,
            "daily_insufficient",
            len(daily),
            block_length + 1,
            "L1: insufficient daily portfolio returns for distinct blocks",
        )
    else:
        ci = block_bootstrap_ci(
            daily,
            block_length=block,
            confidence=cfg["confidence"],
            n_resamples=cfg["bootstrap_resamples"],
            seed=cfg["seed"],
            two_sided=cfg["two_sided_ci"],
        )
        metrics.update(bootstrap_ci_lower=ci.lower, bootstrap_ci_upper=ci.upper)
        if ci.lower == ci.upper:
            _fail(
                gaps,
                reasons,
                "daily_insufficient",
                ci.lower,
                None,
                "L1: degenerate daily bootstrap distribution",
            )
        elif cfg.get("require_positive_ci") and ci.lower <= 0:
            _fail(
                gaps,
                reasons,
                "bootstrap_ci_lower",
                ci.lower,
                0,
                "L1: nonpositive daily CI lower bound",
            )
    limit = cfg.get("max_drawdown_limit")
    if daily and limit is not None and metrics["max_drawdown"] > limit:
        _fail(
            gaps,
            reasons,
            "max_drawdown",
            metrics["max_drawdown"],
            limit,
            "L1: daily portfolio drawdown exceeds limit",
        )
    excess = [
        group["net_return"] - group["benchmark"]
        for group in groups
        if group["benchmark"] is not None and group["capital"] > 0
    ]
    metrics["matched_groups"] = len(excess)
    metrics["worst_tail_mean"] = None
    if len(excess) != len(groups):
        _fail(
            gaps,
            reasons,
            "benchmark_missing",
            len(excess),
            len(groups),
            "L1: missing same-market, same-currency benchmark for holding interval",
        )
    else:
        tail = worst_tail_mean(excess, cfg["worst_tail_fraction"])
        metrics["worst_tail_mean"] = tail
        if "min_tail_excess" in cfg and tail < cfg["min_tail_excess"]:
            _fail(
                gaps,
                reasons,
                "worst_tail_mean",
                tail,
                cfg["min_tail_excess"],
                "L1: holding-period excess tail below limit",
            )
    return _result(gaps, reasons, metrics)


def _gate_l2(candidate: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    gaps: dict[str, dict[str, Any]] = {}
    trials_raw = candidate.get("trials")
    metrics: dict[str, Any] = {}
    if not isinstance(trials_raw, Sequence) or isinstance(trials_raw, (str, bytes)):
        _fail(
            gaps,
            reasons,
            "trials_missing",
            None,
            "list of trial return series",
            "L2: trials family missing (must include successful and failed trials)",
        )
        return _result(gaps, reasons, metrics)
    trials = [list(map(float, series)) for series in trials_raw]
    metrics["parameter_versions"] = len(trials)
    trials = [list(x) for x in dict.fromkeys(tuple(x) for x in trials)]
    n_trials = len(trials)
    metrics["independence_assumption"] = (
        "distinct aligned series treated as independent"
    )
    metrics["n_trials"] = n_trials
    if len({len(x) for x in trials}) == 1:
        metrics["periods"] = len(trials[0])
    if n_trials < 2:
        _fail(
            gaps,
            reasons,
            "trials_count",
            n_trials,
            2,
            "L2: trial family needs at least 2 trials (successes + failures)",
        )
        return _result(gaps, reasons, metrics)
    lengths = {len(s) for s in trials}
    if len(lengths) != 1:
        _fail(
            gaps,
            reasons,
            "trials_length_mismatch",
            sorted(lengths),
            "equal lengths",
            f"L2: trial series must share one length, got {sorted(lengths)}",
        )
        return _result(gaps, reasons, metrics)
    periods = lengths.pop()
    n_blocks = int(cfg["n_train_blocks"])
    min_periods = 2 * n_blocks
    metrics["periods"] = periods
    if periods < min_periods:
        _fail(
            gaps,
            reasons,
            "min_periods",
            periods,
            min_periods,
            f"L2: {periods} periods < {min_periods} needed for {2 * n_blocks} blocks",
        )
        return _result(gaps, reasons, metrics)

    matrix = np.asarray(trials, dtype=float).T  # (periods, trials)
    pbo = pbo_cscv(matrix, n_train_blocks=n_blocks)
    metrics["pbo"] = pbo.pbo
    metrics["pbo_splits"] = pbo.n_splits
    pbo_max = cfg.get("pbo_max")
    if pbo_max is not None and pbo.pbo > pbo_max:
        _fail(
            gaps,
            reasons,
            "pbo",
            pbo.pbo,
            pbo_max,
            f"L2: PBO {pbo.pbo:.4f} > threshold {pbo_max:.4f}",
        )

    strat = candidate.get("strategy_returns")
    strategy = list(map(float, strat)) if strat is not None else trials[-1]
    try:
        dsr = deflated_sharpe_ratio(
            strategy,
            n_trials=n_trials,
            trial_sharpes=[_series_sharpe(s) for s in trials],
        )
    except ValueError as exc:
        _fail(
            gaps,
            reasons,
            "dsr_invalid",
            str(exc),
            "valid strategy series",
            f"L2: DSR could not be computed: {exc}",
        )
        return _result(gaps, reasons, metrics)
    metrics["dsr_probability"] = dsr.probability
    metrics["dsr_sharpe"] = dsr.sharpe
    metrics["dsr_expected_max_sharpe"] = dsr.expected_max_sharpe
    metrics["dsr_skew"] = dsr.skew
    metrics["dsr_kurtosis"] = dsr.kurtosis
    dsr_min = cfg.get("dsr_min")
    if dsr_min is not None and dsr.probability < dsr_min:
        _fail(
            gaps,
            reasons,
            "dsr",
            dsr.probability,
            dsr_min,
            f"L2: DSR probability {dsr.probability:.4f} < threshold {dsr_min:.4f}",
        )
    return _result(gaps, reasons, metrics)


def _series_sharpe(series: Sequence[float]) -> float:
    arr = np.asarray(series, dtype=float)
    if arr.size < 2:
        return 0.0
    std = float(np.std(arr, ddof=1))
    return float(np.mean(arr)) / std if std > 0 else 0.0


# --------------------------------------------------------------------------- L3


def _gate_l3(
    candidate: Mapping[str, Any], cfg: Mapping[str, Any], schedule: FeeSchedule
) -> dict[str, Any]:
    reasons: list[str] = []
    gaps: dict[str, dict[str, Any]] = {}
    trades = list(candidate.get("trades") or [])
    metrics: dict[str, Any] = {"trades": len(trades)}
    if not trades:
        _fail(gaps, reasons, "trades_missing", 0, 1, "L3: no trades provided")
        return _result(gaps, reasons, metrics)

    max_part = cfg.get("max_depth_participation")
    total_fees = total_slip = total_impact = total_net = 0.0
    total_cost = 0.0
    net_returns: list[float] = []
    missing_fees = missing_depth = 0
    estimated = actual = paper = 0
    worst_part = 0.0
    ladder_short = 0
    for idx, trade in enumerate(trades):
        p = _trade_pnl(trade, schedule)
        if not p["fee_resolved"]:
            missing_fees += 1
        else:
            source = p["fee_source"]
            if source == FeeMode.ACTUAL.value:
                actual += 1
            elif source == FeeMode.PAPER.value:
                paper += 1
            else:
                estimated += 1
        total_fees += p["fees"]
        total_slip += p["slippage"]
        total_impact += p["impact"]
        cost = p["fees"] + p["slippage"] + p["impact"]
        total_cost += cost
        total_net += p["net_pnl"]
        if math.isfinite(p["net_return"]):
            net_returns.append(p["net_return"])

        order_size = trade.get("order_size")
        depth = trade.get("available_depth")
        exit_depth = trade.get("exit_depth", depth)
        if any(
            type(v) not in (float, int) or not math.isfinite(v) or v <= 0
            for v in (order_size, depth, exit_depth)
        ):
            missing_depth += 1
        else:
            participation = order_size / min(depth, exit_depth)
            worst_part = max(worst_part, participation)
            if max_part is not None and participation > max_part:
                gap_key = f"participation:{trade.get('id', idx)}"
                _fail(
                    gaps,
                    reasons,
                    gap_key,
                    participation,
                    max_part,
                    f"L3: trade {trade.get('id', idx)} order/depth {participation:.4f} > {max_part:.4f}",
                )
        tiers = trade.get("fill_tiers")
        if tiers:
            filled = sum(float(t.get("quantity", 0)) for t in tiers)
            if order_size is not None and filled < float(order_size):
                ladder_short += 1
                _fail(
                    gaps,
                    reasons,
                    f"fill_tiers:{trade.get('id', idx)}",
                    filled,
                    float(order_size),
                    f"L3: trade {trade.get('id', idx)} fill tiers cover {filled} < order {order_size}",
                )

    metrics.update(
        total_fees=total_fees,
        total_slippage=total_slip,
        total_impact=total_impact,
        total_cost=total_cost,
        total_net_pnl=total_net,
        mean_net_return=float(np.mean(net_returns)) if net_returns else None,
        max_participation=None if missing_depth else worst_part,
        missing_fee_trades=missing_fees,
        missing_depth_trades=missing_depth,
        estimated_fee_trades=estimated,
        actual_fee_trades=actual,
        paper_fee_trades=paper,
        ladder_short_trades=ladder_short,
    )
    if missing_fees:
        metrics.update(
            total_net_pnl=None, total_cost=None, total_fees=None, mean_net_return=None
        )
        _fail(
            gaps,
            reasons,
            "missing_fees",
            missing_fees,
            0,
            f"L3: {missing_fees} trade(s) have neither real fees nor fee_inputs to estimate",
        )
    if missing_depth:
        _fail(
            gaps,
            reasons,
            "missing_depth",
            missing_depth,
            0,
            f"L3: {missing_depth} trade(s) lack order_size/available_depth for participation check",
        )
    currencies = {trade.get("currency") for trade in trades}
    if len(currencies) > 1:
        metrics.update(
            total_net_pnl=None,
            total_cost=None,
            total_fees=None,
            total_slippage=None,
            total_impact=None,
        )
        if cfg.get("require_positive_net"):
            _fail(
                gaps,
                reasons,
                "fx_missing",
                None,
                None,
                "L3: no FX basis for a combined after-cost PnL",
            )
    elif not missing_fees and cfg.get("require_positive_net") and total_net <= 0:
        _fail(
            gaps,
            reasons,
            "after_cost_not_positive",
            total_net,
            0.0,
            f"L3: after-cost net PnL {total_net:.2f} <= 0",
        )
    if (
        not missing_fees
        and cfg.get("require_positive_net")
        and net_returns
        and float(np.mean(net_returns)) <= 0
    ):
        _fail(
            gaps,
            reasons,
            "after_cost_return_not_positive",
            float(np.mean(net_returns)),
            0.0,
            f"L3: after-cost mean return {float(np.mean(net_returns)):.6f} <= 0",
        )
    return _result(gaps, reasons, metrics)


# --------------------------------------------------------------------------- L4


def linked_closes(rows, link, version=None):
    cutoff = _parse_time(link.get("linked_at"))
    expected = link.get("strategy_version", link.get("version"))
    if expected is not None and version is not None and expected != version:
        return []
    if cutoff is None and expected is None:
        return rows
    closed = []
    for row in rows:
        if not isinstance(row, Mapping):
            if cutoff is None:
                closed.append(row)
            continue
        exit_time = _parse_time(row.get("exit_time"))
        if cutoff is not None and (exit_time is None or exit_time < cutoff):
            continue
        actual = row.get("strategy_version", row.get("version", expected))
        if expected is None or actual == expected:
            closed.append(row)
    return closed


def _gate_l4(candidate: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    gaps: dict[str, dict[str, Any]] = {}
    paper = candidate.get("paper")
    metrics: dict[str, Any] = {}
    if not isinstance(paper, Mapping) or not paper:
        _fail(
            gaps,
            reasons,
            "paper_missing",
            None,
            "paper record",
            "L4: paper trial record missing",
        )
        return _result(gaps, reasons, metrics)
    positions = list(paper.get("open_positions") or [])
    closed_raw = list(paper.get("closed_trades") or [])

    per_market: dict[str, int] = {}
    symbols: list[str] = []
    risks: list[float] = []
    missing_risk = 0
    for pos_i, pos in enumerate(positions):
        market = str(pos.get("market", "unknown"))
        per_market[market] = per_market.get(market, 0) + 1
        sym = pos.get("symbol")
        if sym is not None:
            symbols.append(str(sym))
        raw_risk = pos.get("new_risk")
        risk: float | None = None
        if raw_risk is not None and not isinstance(raw_risk, bool):
            try:
                risk = float(raw_risk)
            except (TypeError, ValueError):
                risk = None
        if risk is None or not math.isfinite(risk) or risk < 0:
            missing_risk += 1
            actual = (
                float(raw_risk)
                if isinstance(raw_risk, (int, float))
                and not isinstance(raw_risk, bool)
                and math.isfinite(float(raw_risk))
                else (None if raw_risk is None else str(raw_risk))
            )
            _fail(
                gaps,
                reasons,
                f"new_risk_missing:{pos_i}",
                actual,
                "finite number >= 0",
                f"L4: position {pos_i} new_risk is missing or invalid",
            )
            continue
        risks.append(risk)
    max_mkt = cfg.get("max_positions_per_market")
    for market, count in per_market.items():
        if max_mkt is not None and count > max_mkt:
            _fail(
                gaps,
                reasons,
                f"market_positions:{market}",
                count,
                max_mkt,
                f"L4: {count} parallel positions in {market} > {max_mkt}",
            )
    max_parallel = cfg.get("max_parallel_positions")
    if max_parallel is not None and len(positions) > max_parallel:
        _fail(
            gaps,
            reasons,
            "max_parallel_positions",
            len(positions),
            max_parallel,
            f"L4: {len(positions)} parallel positions > {max_parallel}",
        )
    max_risk_pos = cfg.get("max_new_risk_per_position")
    for pos_i, risk in enumerate(risks):
        if max_risk_pos is not None and risk > max_risk_pos:
            _fail(
                gaps,
                reasons,
                f"new_risk_per_position:{pos_i}",
                risk,
                max_risk_pos,
                f"L4: position {pos_i} new risk {risk:.4f} > {max_risk_pos:.4f}",
            )
    total_risk = sum(risks)
    max_total = cfg.get("max_total_new_risk")
    if max_total is not None and total_risk > max_total:
        _fail(
            gaps,
            reasons,
            "total_new_risk",
            total_risk,
            max_total,
            f"L4: total new risk {total_risk:.4f} > {max_total:.4f}",
        )
    if cfg.get("one_per_symbol") and len(symbols) != len(set(symbols)):
        dupes = sorted({s for s in symbols if symbols.count(s) > 1})
        _fail(
            gaps,
            reasons,
            "one_per_symbol",
            dupes,
            "unique symbols",
            f"L4: duplicate open symbol(s): {dupes}",
        )

    linked = paper.get("strategy_trial_id") and any(
        paper.get(k) is not None for k in ("linked_at", "version", "strategy_version")
    )
    if linked:
        closed_raw = linked_closes(closed_raw, paper, candidate.get("version"))
    closed_returns: list[float] = []
    for item in closed_raw:
        if isinstance(item, Mapping):
            val = item.get("net_return", item.get("return"))
            if val is not None:
                closed_returns.append(float(val))
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            closed_returns.append(float(item))
    min_closed = cfg.get("min_closed_trades")
    metrics.update(
        open_positions=len(positions),
        positions_per_market=per_market,
        total_new_risk=total_risk,
        missing_new_risk=missing_risk,
        closed_trades=len(closed_returns),
    )
    if min_closed is not None and len(closed_returns) < min_closed:
        _fail(
            gaps,
            reasons,
            "min_closed_trades",
            len(closed_returns),
            min_closed,
            f"L4: {len(closed_returns)} closed paper trades < {min_closed}",
        )

    oos_raw = None if linked else paper.get("oos_returns")
    oos = [float(x) for x in oos_raw] if oos_raw is not None else closed_returns
    window = cfg.get("rolling_oos_window")
    metrics["oos_series_length"] = len(oos)
    if window is None:
        return _result(gaps, reasons, metrics)
    if len(oos) < window:
        _fail(
            gaps,
            reasons,
            "rolling_oos_length",
            len(oos),
            window,
            f"L4: {len(oos)} returns < rolling window {window} for OOS revalidation",
        )
    else:
        means = [
            float(np.mean(oos[i : i + window])) for i in range(0, len(oos) - window + 1)
        ]
        worst = min(means)
        metrics["rolling_oos_windows"] = len(means)
        metrics["worst_rolling_oos_mean"] = worst
        if cfg.get("require_oos_positive") and worst <= 0:
            _fail(
                gaps,
                reasons,
                "rolling_oos_not_positive",
                worst,
                0.0,
                f"L4: worst rolling {window}-trade OOS mean {worst:.6f} <= 0",
            )
    return _result(gaps, reasons, metrics)


# --------------------------------------------------------------------------- entry


def _result(
    gaps: dict[str, dict[str, Any]], reasons: list[str], metrics: dict[str, Any]
) -> dict[str, Any]:
    return {
        "passed": not reasons,
        "reasons": reasons,
        "metrics": metrics,
        "gaps": gaps,
    }


def evaluate_layers(
    candidate: Mapping[str, Any],
    config: Mapping[str, Any] | None = None,
    *,
    schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
) -> dict[str, Any]:
    """Run all five layers and return per-layer verdicts / 逐层评估."""
    if not isinstance(candidate, Mapping):
        raise ValueError("candidate must be a mapping")
    cfg = merge_config(config)
    layers = {
        "L0": _gate_l0(candidate, cfg["L0"]),
        "L1": _gate_l1(candidate, cfg["L1"], schedule),
        "L2": _gate_l2(candidate, cfg["L2"]),
        "L3": _gate_l3(candidate, cfg["L3"], schedule),
        "L4": _gate_l4(candidate, cfg["L4"]),
    }
    for name, criteria in _CRITERIA.items():
        if name != "L0":
            layers[name]["measurement_only"] = not bool(
                criteria.intersection(cfg[name])
            )
            if layers[name]["measurement_only"]:
                layers[name]["passed"] = False
    layers["passed"] = all(
        layers[name]["passed"] for name in ("L0", "L1", "L2", "L3", "L4")
    )
    return layers

"""Minimal backtest engine: bars + template params -> trades, equity, metrics, candidate.

回测引擎最小版：把 K 线按模板规则跑成交易序列、净值曲线和直接能喂给
``gates.evaluate_layers`` 的 candidate dict。

Execution model / 执行口径（无未来数据）:
- Every decision is taken on the close of bar ``t`` using bars ``0..t`` only.
- Orders fill at the **open of bar ``t+1``** (T+1 / next-bar fill); an open
  position at the last bar is liquidated at that bar's close with
  ``exit_reason="end_of_data"``.
- ``min_holding_bars`` is the minimum number of bars between the
  entry fill and the exit fill; an entry is skipped when fewer bars remain.
- ``time_key`` must be strictly increasing; bars are never sorted silently.

Costs / 成本:
- Fees come from :func:`compute_fee` (``FeeSchedule``; callers pass one from a
  trial's ``fee_config``, else the replaceable Futu snapshot
  ``DEFAULT_FEE_SCHEDULE``), both sides, marked ``fee_source="estimated"``; the
  buy/sell totals are summed into ``trade["fees"]``.
- ``initial_capital``, ``slippage_bps`` and ``impact_bps`` are required; the
  engine has no default amount or cost assumption.
- Slippage and impact are ``notional * bps / 1e4`` per side, reported separately
  in ``trade["slippage"]`` / ``trade["impact"]`` so the gate's
  ``net_pnl = cashflow - fees - slippage - impact`` matches this engine's
  ``net_return`` exactly (prices stay raw; costs are itemised).

Templates / 模板:
Every template parameter must be supplied by the caller; there are no built-in
default values (``TEMPLATE_PARAMS`` is the contract only). A missing parameter
is refused, never filled with a developer-chosen threshold.
``trend`` — long when ``close > SMA(ma_window)`` and the ``lookback``-bar return
  exceeds ``min_return``. Exits (priority order), all on close decisions:
  ``stop_loss`` when close return <= ``-band`` (only if ``band`` is set);
  ``trailing_stop`` once peak gain >= ``arm_gain`` and close <= peak*(1-``give_back``);
  ``stale`` once held bars >= ``stale_days`` and close return <= ``stale_max_return``.
``breakout`` — long when close > highest high of the previous ``breakout_window``
  bars and volume > ``volume_ratio`` * mean volume of the previous
  ``volume_window`` bars. Exits: ``stop_loss`` (close return <= -``stop_loss``),
  ``take_profit`` (close return >= ``take_profit``), ``time_exit`` (held bars >=
  ``max_holding_days``).

Candidate stubs / candidate 缺口（调用方补）:
- ``data`` defaults to optimistic provenance (``adjusted_prices=True``,
  ``calendar_consistent=True``, timestamps = last ``time_key`` when ISO/date);
  pass ``data=...`` with the real provenance.
- ``benchmark_return`` defaults to ``None`` (omitted from the candidate); pass
  the real benchmark per group. L1 fails ``benchmark_missing`` without it.
- ``trials`` (whole family, successes + failures) and ``strategy_returns`` feed
  L2, ``paper`` feeds L4 — pass them when available; without them the gate
  reports ``trials_missing`` / ``paper_missing`` rather than raising.
- ``available_depth`` is the entry bar's ``volume`` (pass ``available_depth``
  to override; missing volume leaves it ``None`` and L3 reports missing depth).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    FeeSchedule,
    compute_fee,
)

#: Parameter names each template requires; values come only from the caller.
TEMPLATE_PARAMS: dict[str, frozenset[str]] = {
    "trend": frozenset(
        {
            "ma_window",
            "lookback",
            "min_return",
            "band",
            "arm_gain",
            "give_back",
            "stale_days",
            "stale_max_return",
            "target_weight",
            "lot_size",
            "min_holding_bars",
        }
    ),
    "breakout": frozenset(
        {
            "breakout_window",
            "volume_window",
            "volume_ratio",
            "stop_loss",
            "take_profit",
            "max_holding_days",
            "target_weight",
            "lot_size",
            "min_holding_bars",
        }
    ),
}


def _merge_params(template: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    if template not in TEMPLATE_PARAMS:
        raise ValueError(
            f"unknown template {template!r}; expected one of {sorted(TEMPLATE_PARAMS)}"
        )
    if not isinstance(params, Mapping):
        raise ValueError(
            f"params for template {template!r} must be an object with every param"
        )
    unknown = sorted(set(params) - TEMPLATE_PARAMS[template])
    if unknown:
        raise ValueError(f"unknown params for template {template!r}: {unknown}")
    missing = sorted(TEMPLATE_PARAMS[template] - set(params))
    if missing:
        raise ValueError(f"missing params for template {template!r}: {missing}")
    merged = dict(params)
    for key in (
        "ma_window",
        "lookback",
        "stale_days",
        "breakout_window",
        "volume_window",
        "max_holding_days",
        "lot_size",
        "min_holding_bars",
    ):
        if key in merged and int(merged[key]) < 1:
            raise ValueError(f"param {key!r} must be >= 1")
    return merged


def _validate_bars(bars: Sequence[Mapping[str, Any]], need_high: bool) -> None:
    prev: Any = None
    for i, bar in enumerate(bars):
        for key in ("time_key", "open", "close"):
            if key not in bar:
                raise ValueError(f"bar {i} missing {key!r}")
        if need_high and ("high" not in bar or "volume" not in bar):
            raise ValueError(f"bar {i} missing 'high'/'volume' required by breakout")
        if i and not bar["time_key"] > prev:
            raise ValueError(
                f"time_key must be strictly increasing at bar {i}: "
                f"{bar['time_key']!r} <= {prev!r}"
            )
        prev = bar["time_key"]


def _resolve_market(code: str, market: str | None) -> str:
    if market:
        if market not in ("HK", "US"):
            raise ValueError(f"market must be 'HK' or 'US', got {market!r}")
        return market
    upper = code.upper()
    if upper.endswith(".US"):
        return "US"
    if upper.endswith(".HK"):
        return "HK"
    return "HK"


def _side_costs(
    schedule: FeeSchedule,
    market: str,
    side: str,
    price: float,
    qty: int,
    slippage_bps: float,
    impact_bps: float,
) -> tuple[float, float, float]:
    """Return (fee, slippage, impact) in currency for one side / 单边成本."""
    fee = float(
        compute_fee(
            schedule,
            market=market,
            instrument="stock",
            side=side,
            price=price,
            quantity=qty,
            mode=FeeMode.ESTIMATED,
        ).total
    )
    notional = price * qty
    return (
        fee,
        notional * slippage_bps / 1e4,
        notional * impact_bps / 1e4,
    )


def _signal_trend(
    bars: Sequence[Mapping[str, Any]], t: int, p: Mapping[str, Any]
) -> bool:
    ma_w, lookback = int(p["ma_window"]), int(p["lookback"])
    if t < max(ma_w, lookback):
        return False
    close = float(bars[t]["close"])
    sma = sum(float(bars[j]["close"]) for j in range(t - ma_w + 1, t + 1)) / ma_w
    ret = close / float(bars[t - lookback]["close"]) - 1.0
    return close > sma and ret > float(p["min_return"])


def _exit_trend(
    bars: Sequence[Mapping[str, Any]],
    t: int,
    entry_price: float,
    peak: float,
    held_bars: int,
    p: Mapping[str, Any],
) -> str | None:
    ret = float(bars[t]["close"]) / entry_price - 1.0
    band = p["band"]
    if band is not None and band > 0 and ret <= -float(band):
        return "stop_loss"
    gain = peak / entry_price - 1.0
    if gain >= float(p["arm_gain"]) and float(bars[t]["close"]) <= peak * (
        1.0 - float(p["give_back"])
    ):
        return "trailing_stop"
    if held_bars >= int(p["stale_days"]) and ret <= float(p["stale_max_return"]):
        return "stale"
    return None


def _signal_breakout(
    bars: Sequence[Mapping[str, Any]], t: int, p: Mapping[str, Any]
) -> bool:
    n, vw = int(p["breakout_window"]), int(p["volume_window"])
    if t < max(n, vw):
        return False
    prior_high = max(float(bars[j]["high"]) for j in range(t - n, t))
    avg_vol = sum(float(bars[j]["volume"]) for j in range(t - vw, t)) / vw
    if avg_vol <= 0:
        return False
    return (
        float(bars[t]["close"]) > prior_high
        and float(bars[t]["volume"]) > float(p["volume_ratio"]) * avg_vol
    )


def _exit_breakout(
    bars: Sequence[Mapping[str, Any]],
    t: int,
    entry_price: float,
    held_bars: int,
    p: Mapping[str, Any],
) -> str | None:
    ret = float(bars[t]["close"]) / entry_price - 1.0
    if ret <= -float(p["stop_loss"]):
        return "stop_loss"
    if ret >= float(p["take_profit"]):
        return "take_profit"
    if held_bars >= int(p["max_holding_days"]):
        return "time_exit"
    return None


def _iso_time(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def run_backtest(
    bars: Sequence[Mapping[str, Any]],
    template: str,
    params: Mapping[str, Any],
    *,
    initial_capital: float,
    slippage_bps: float,
    impact_bps: float,
    fee_schedule: FeeSchedule = DEFAULT_FEE_SCHEDULE,
    code: str = "UNKNOWN",
    market: str | None = None,
    available_depth: float | None = None,
    candidate_id: str | None = None,
    data: Mapping[str, Any] | None = None,
    benchmark_return: float | None = None,
    trials: Sequence[Sequence[float]] | None = None,
    strategy_returns: Sequence[float] | None = None,
    paper: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one template over bars and return trades, equity, metrics, candidate.

    输入 bars（time_key/open/high/low/close/volume/turnover，time_key 严格递增）
    与模板参数，返回 ``{"template", "params", "trades", "equity_curve",
    "metrics", "candidate"}``；``candidate`` 可直接交给
    ``gates.evaluate_layers(candidate, config)``。
    """
    if initial_capital <= 0:
        raise ValueError("initial_capital must be > 0")
    if slippage_bps < 0 or impact_bps < 0:
        raise ValueError("slippage_bps and impact_bps must be >= 0")
    p = _merge_params(template, params)
    _validate_bars(bars, need_high=template == "breakout")
    mk = _resolve_market(code, market)
    lot = int(p["lot_size"])
    target_weight = float(p["target_weight"])
    min_hold = int(p["min_holding_bars"])

    cash = float(initial_capital)
    trades: list[dict[str, Any]] = []
    equity_curve: dict[Any, float] = {}
    holding: dict[str, Any] | None = None
    pending_entry = False
    pending_exit: str | None = None
    n = len(bars)

    def close_position(t: int, price: float, reason: str) -> None:
        nonlocal cash, holding
        assert holding is not None
        qty = holding["qty"]
        fee, slip, imp = _side_costs(
            fee_schedule, mk, "sell", price, qty, slippage_bps, impact_bps
        )
        exit_cost = fee + slip + imp
        cash += price * qty - exit_cost
        entry_price = holding["entry_price"]
        capital = qty * entry_price
        cashflow = qty * (price - entry_price)
        fees = holding["fees"] + fee
        slippage = holding["slippage"] + slip
        impact = holding["impact"] + imp
        net_pnl = cashflow - fees - slippage - impact
        held = t - holding["entry_idx"]
        depth = (
            float(available_depth) if available_depth is not None else holding["depth"]
        )
        trades.append(
            {
                "id": f"{code}#{len(trades)}",
                "code": code,
                "symbol": code,
                "entry_time": holding["entry_time"],
                "exit_time": bars[t]["time_key"],
                "entry_price": entry_price,
                "exit_price": price,
                "qty": qty,
                "fees": fees,
                "fee_source": FeeMode.ESTIMATED.value,
                "slippage": slippage,
                "impact": impact,
                "gross_return": (price - entry_price) / entry_price,
                "net_return": net_pnl / capital,
                "holding_period": held,
                "holding_days": held,
                "exit_reason": reason,
                "capital": capital,
                "cashflow": cashflow,
                "order_size": qty,
                "available_depth": depth,
                "fill_tiers": [{"quantity": qty, "price": entry_price}],
            }
        )
        holding = None

    for t, bar in enumerate(bars):
        close = float(bar["close"])
        open_ = float(bar["open"])

        # 1) fill yesterday's exit at today's open
        if pending_exit is not None and holding is not None:
            close_position(t, open_, pending_exit)
            pending_exit = None

        # 2) fill yesterday's entry at today's open, only if min hold fits
        if pending_entry:
            pending_entry = False
            if holding is None and t + min_hold <= n - 1:
                qty = int(math.floor(cash * target_weight / open_ / lot)) * lot
                while qty > 0:
                    fee, slip, imp = _side_costs(
                        fee_schedule,
                        mk,
                        "buy",
                        open_,
                        qty,
                        slippage_bps,
                        impact_bps,
                    )
                    entry_cost = fee + slip + imp
                    if open_ * qty + entry_cost <= cash:
                        cash -= open_ * qty + entry_cost
                        holding = {
                            "entry_idx": t,
                            "entry_time": bar["time_key"],
                            "entry_price": open_,
                            "qty": qty,
                            "peak": open_,
                            "fees": fee,
                            "slippage": slip,
                            "impact": imp,
                            "depth": (
                                float(bar["volume"])
                                if bar.get("volume") is not None
                                else None
                            ),
                        }
                        break
                    qty -= lot

        # 3) liquidate any open position on the last bar at its close
        if holding is not None and t == n - 1:
            close_position(t, close, "end_of_data")
            pending_exit = None

        # 4) decisions on today's close (bars 0..t only)
        if holding is not None:
            holding["peak"] = max(holding["peak"], close)
            completed = t - holding["entry_idx"]
            held_bars = completed + 1  # after the next-open fill
            if pending_exit is None and held_bars >= min_hold:
                if template == "trend":
                    pending_exit = _exit_trend(
                        bars,
                        t,
                        holding["entry_price"],
                        holding["peak"],
                        held_bars,
                        p,
                    )
                else:
                    pending_exit = _exit_breakout(
                        bars,
                        t,
                        holding["entry_price"],
                        held_bars,
                        p,
                    )
        elif pending_exit is None and t + min_hold <= n - 1:
            signal = (
                _signal_trend(bars, t, p)
                if template == "trend"
                else _signal_breakout(bars, t, p)
            )
            if signal:
                pending_entry = True

        equity_curve[bar["time_key"]] = (
            cash + holding["qty"] * close if holding is not None else cash
        )

    metrics = _metrics(equity_curve, trades, initial_capital, cash)
    candidate = _candidate(
        bars,
        template,
        p,
        trades,
        candidate_id,
        data,
        benchmark_return,
        trials,
        strategy_returns,
        paper,
        code,
    )
    return {
        "template": template,
        "params": p,
        "trades": trades,
        "equity_curve": equity_curve,
        "metrics": metrics,
        "candidate": candidate,
    }


def _metrics(
    equity_curve: Mapping[Any, float],
    trades: Sequence[Mapping[str, Any]],
    initial_capital: float,
    final_cash: float,
) -> dict[str, Any]:
    peak = initial_capital
    max_dd = 0.0
    for value in equity_curve.values():
        peak = max(peak, value)
        if peak > 0:
            max_dd = max(max_dd, 1.0 - value / peak)
    wins = sum(1 for tr in trades if tr["net_return"] > 0)
    n = len(trades)
    return {
        "n_trades": n,
        "total_return": final_cash / initial_capital - 1.0,
        "final_equity": final_cash,
        "max_drawdown": max_dd,
        "win_rate": wins / n if n else 0.0,
        "mean_gross_return": (
            sum(tr["gross_return"] for tr in trades) / n if n else 0.0
        ),
        "mean_net_return": (sum(tr["net_return"] for tr in trades) / n if n else 0.0),
        "total_net_pnl": sum(
            tr["cashflow"] - tr["fees"] - tr["slippage"] - tr["impact"] for tr in trades
        ),
        "total_fees": sum(tr["fees"] for tr in trades),
        "total_slippage": sum(tr["slippage"] for tr in trades),
        "total_impact": sum(tr["impact"] for tr in trades),
    }


def _candidate(
    bars: Sequence[Mapping[str, Any]],
    template: str,
    params: Mapping[str, Any],
    trades: list[dict[str, Any]],
    candidate_id: str | None,
    data: Mapping[str, Any] | None,
    benchmark_return: float | None,
    trials: Sequence[Sequence[float]] | None,
    strategy_returns: Sequence[float] | None,
    paper: Mapping[str, Any] | None,
    code: str,
) -> dict[str, Any]:
    last = _iso_time(bars[-1]["time_key"]) if bars else None
    stub: dict[str, Any] = {
        "adjusted_prices": True,
        "calendar_consistent": True,
        "future_fields": [],
    }
    if last is not None:
        stub["source_time"] = last
        stub["decision_time"] = last
    candidate: dict[str, Any] = {
        "id": candidate_id or f"{template}:{code}",
        "data": {**stub, **dict(data or {})},
        "trades": trades,
        "template": template,
        "params": dict(params),
    }
    if benchmark_return is not None:
        candidate["benchmark_return"] = float(benchmark_return)
    if trials is not None:
        candidate["trials"] = [list(map(float, series)) for series in trials]
    if strategy_returns is not None:
        candidate["strategy_returns"] = list(map(float, strategy_returns))
    if paper is not None:
        candidate["paper"] = dict(paper)
    return candidate

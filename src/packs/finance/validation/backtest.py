"""Minimal backtest engine: bars + template params -> trades, equity, metrics, candidate.

回测引擎最小版：把 K 线按模板规则跑成交易序列、净值曲线和直接能喂给
``gates.evaluate_layers`` 的 candidate dict。

Execution model / 执行口径（无未来数据）:
- Every decision is taken on the close of bar ``t`` using bars ``0..t`` only.
- Orders fill at the **open of bar ``t+1``** (T+1 / next-bar fill); an open
  position in fixed-window mode (settle_at_end=True) at the last bar is liquidated at that bar's close with
  ``exit_reason="end_of_data"``.
- ``min_holding_bars`` is the minimum number of bars between the
  entry fill and the exit fill; terminal settlement is separate from strategy exits.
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

``orb`` uses completed one-minute bars from the HK/US regular open.
``event`` consumes an observed boolean event flag on each bar.
``options_hedge`` uses long put premium bars and contract quantities.

The caller supplies provenance, matched per-trade benchmark returns, family and
paper records. Depth is observed at the fill, never inferred from daily volume.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from market_protocol.calendars import get_calendar

from market_protocol.symbology import from_instrument_key, market_home, market_of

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


_RISK = TEMPLATE_PARAMS["breakout"] - {
    "breakout_window",
    "volume_window",
    "volume_ratio",
}
TEMPLATE_PARAMS.update(
    orb=_RISK | {"opening_minutes"},
    event=_RISK | {"window_days"},
    options_hedge=_RISK | {"contract_multiplier", "lookback", "min_return"},
)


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
    for key, value in merged.items():
        if key == "band" and value is None:
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"param {key!r} must be finite")
    for key in (
        "opening_minutes",
        "window_days",
        "contract_multiplier",
        "ma_window",
        "lookback",
        "stale_days",
        "breakout_window",
        "volume_window",
        "max_holding_days",
        "lot_size",
        "min_holding_bars",
    ):
        if key in merged and (int(merged[key]) != merged[key] or merged[key] < 1):
            raise ValueError(f"param {key!r} must be >= 1")
    return merged


def _validate_bars(
    bars: Sequence[Mapping[str, Any]], template: str, market: str
) -> None:
    need_high = template in ("breakout", "orb")
    prev: Any = None
    for i, bar in enumerate(bars):
        for key in ("time_key", "open", "close"):
            if key not in bar:
                raise ValueError(f"bar {i} missing {key!r}")
        if need_high and ("high" not in bar or "volume" not in bar):
            raise ValueError(f"bar {i} missing 'high'/'volume' required by {template}")
        keys = ["open", "close"]
        if need_high:
            keys.extend(["high", "volume"])
        if template == "orb":
            keys.append("low")
        if template == "event" and not isinstance(bar.get("event"), bool):
            raise ValueError(f"bar {i} requires observed event flag")
        if template == "event" and bar["event"]:
            observed = bar.get("event_available_at")
            if observed:
                key = str(bar["time_key"])
                venue, zone_name = market_home(market.lower())
                zone = ZoneInfo(zone_name)
                decision = datetime.fromisoformat(key)
                if len(key) == 10:
                    close = get_calendar(venue).session_close_ms(decision.date())
                    if close is None:
                        raise ValueError(f"bar {i} has no trading session")
                    decision = datetime.fromtimestamp(close / 1000, zone)
                elif decision.tzinfo is None:
                    decision = decision.replace(tzinfo=zone)
                available = datetime.fromisoformat(str(observed))
                if available.tzinfo is None:
                    available = available.replace(tzinfo=zone)
                if available > decision:
                    raise ValueError(f"bar {i} event not yet observable")
        if bar.get("closed") is False:
            raise ValueError(f"bar {i} incomplete")
        for key in keys:
            if key not in bar:
                raise ValueError(f"bar {i} missing {key}")
            value = bar[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                or (key != "volume" and value == 0)
            ):
                raise ValueError(f"bar {i} invalid {key}")
        if template == "orb" and not (
            bar["low"]
            <= min(bar["open"], bar["close"])
            <= max(bar["open"], bar["close"])
            <= bar["high"]
        ):
            raise ValueError(f"bar {i} invalid high/low")
        if i and not bar["time_key"] > prev:
            raise ValueError(
                f"time_key must be strictly increasing at bar {i}: "
                f"{bar['time_key']!r} <= {prev!r}"
            )
        prev = bar["time_key"]


def _resolve_market(code: str, market: str | None) -> str:
    return market_of(instrument(code, market)).upper()


def instrument(code: str, market: str | None = None):
    """Normalize broker prefix/suffix codes and explicit protocol keys, never guess a venue."""
    upper = code.strip().upper()
    prefix, _, rest = upper.partition(".")
    stem, _, suffix = upper.rpartition(".")
    if prefix in ("HK", "US") and rest:
        stem, suffix = rest, prefix
    elif not stem:
        stem, suffix = upper, market or ""
    if not suffix:
        raise ValueError(f"explicit market required for {code!r}")
    if suffix in ("HK", "US"):
        suffix = market_home(suffix.lower())[0]
    ref = from_instrument_key(f"{stem}.{suffix}")
    resolved = market_of(ref).upper()
    if resolved not in ("HK", "US") or (market and resolved != market):
        raise ValueError(f"unsupported or conflicting market for {code!r}: {market}")
    return ref


def _side_costs(
    schedule: FeeSchedule,
    market: str,
    side: str,
    price: float,
    qty: int,
    slippage_bps: float,
    impact_bps: float,
    kind: str,
    multiplier: int,
) -> tuple[float, float, float]:
    """Return (fee, slippage, impact) in currency for one side / 单边成本."""
    fee = float(
        compute_fee(
            schedule,
            market=market,
            instrument=kind,
            multiplier=multiplier,
            side=side,
            price=price,
            quantity=qty,
            mode=FeeMode.ESTIMATED,
        ).total
    )
    notional = price * qty * multiplier
    return (
        fee,
        notional * slippage_bps / 1e4,
        notional * impact_bps / 1e4,
    )


def _signal_trend(
    bars: Sequence[Mapping[str, Any]], t: int, p: Mapping[str, Any]
) -> bool:
    ma_w, lookback = int(p["ma_window"]), int(p["lookback"])
    if t < max(ma_w - 1, lookback):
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
    peak: float,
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


def _signal_orb(bars, t, p):
    # Exchange-local one-minute bars labelled by start time.
    now = datetime.fromisoformat(str(bars[t]["time_key"]))
    start = now.replace(hour=9, minute=30, second=0, microsecond=0)
    elapsed = int((now - start).total_seconds() // 60)
    n = int(p["opening_minutes"])
    if len(str(bars[t]["time_key"])) <= 10:
        raise ValueError("orb requires intraday time_key")
    if elapsed < n:
        return False
    first = t
    while first and str(bars[first - 1]["time_key"])[:10] == str(now.date()):
        first -= 1
    opening = bars[first : min(first + n, t)]
    if len(opening) != n or any(
        (datetime.fromisoformat(str(b["time_key"])) - start).total_seconds() != i * 60
        for i, b in enumerate(opening)
    ):
        raise ValueError("missing opening minute bars")
    return bars[t]["volume"] > 0 and bars[t]["close"] > max(b["high"] for b in opening)


def _signal_event(bars, t, p):
    today = date.fromisoformat(str(bars[t]["time_key"])[:10])
    for i in range(t, -1, -1):
        if (today - date.fromisoformat(str(bars[i]["time_key"])[:10])).days >= p[
            "window_days"
        ]:
            break
        if bars[i]["event"]:
            return True
    return False


def _signal_put(bars, t, p):
    # Long protective put, measured on its premium series.
    n = int(p["lookback"])
    return t >= n and bars[t]["close"] / bars[t - n]["close"] - 1 > p["min_return"]


_TEMPLATES = {
    "trend": (_signal_trend, _exit_trend),
    "breakout": (_signal_breakout, _exit_breakout),
    "orb": (_signal_orb, _exit_breakout),
    "event": (_signal_event, _exit_breakout),
    "options_hedge": (_signal_put, _exit_breakout),
}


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
    settle_at_end: bool = True,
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
    if not all(math.isfinite(x) for x in (initial_capital, slippage_bps, impact_bps)):
        raise ValueError("capital and costs must be finite")
    if initial_capital <= 0:
        raise ValueError("initial_capital must be > 0")
    if slippage_bps < 0 or impact_bps < 0:
        raise ValueError("slippage_bps and impact_bps must be >= 0")
    p = _merge_params(template, params)
    mk = _resolve_market(code, market)
    _validate_bars(bars, template, mk)
    signal, exit_signal = _TEMPLATES[template]
    kind = "option" if template == "options_hedge" else "stock"
    multiplier = int(p["contract_multiplier"]) if kind == "option" else 1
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
            fee_schedule,
            mk,
            "sell",
            price,
            qty,
            slippage_bps,
            impact_bps,
            kind,
            multiplier,
        )
        exit_cost = fee + slip + imp
        cash += price * qty * multiplier - exit_cost
        entry_price = holding["entry_price"]
        capital = qty * entry_price * multiplier
        cashflow = qty * multiplier * (price - entry_price)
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
                "instrument": kind,
                "contract_multiplier": multiplier,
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
                "exit_depth": available_depth
                if available_depth is not None
                else bars[t].get(
                    "close_depth" if reason == "end_of_data" else "open_depth"
                ),
                "entry_index": holding["entry_idx"],
                "exit_index": t,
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

        # 2) fill yesterday's entry at today's open
        if pending_entry:
            pending_entry = False
            if holding is None and (
                template != "orb"
                or str(bar["time_key"])[:10] == str(bars[t - 1]["time_key"])[:10]
            ):
                qty = (
                    int(
                        math.floor(
                            cash * min(1, target_weight) / open_ / multiplier / lot
                        )
                    )
                    * lot
                )
                while qty > 0:
                    fee, slip, imp = _side_costs(
                        fee_schedule,
                        mk,
                        "buy",
                        open_,
                        qty,
                        slippage_bps,
                        impact_bps,
                        kind,
                        multiplier,
                    )
                    entry_cost = fee + slip + imp
                    if open_ * qty * multiplier + entry_cost <= cash:
                        cash -= open_ * qty * multiplier + entry_cost
                        holding = {
                            "entry_idx": t,
                            "entry_time": bar["time_key"],
                            "entry_price": open_,
                            "qty": qty,
                            "instrument": kind,
                            "contract_multiplier": multiplier,
                            "peak": open_,
                            "fees": fee,
                            "slippage": slip,
                            "impact": imp,
                            "depth": bar.get("open_depth"),
                        }
                        break
                    qty -= lot

        # 3) liquidate any open position on the last bar at its close
        if settle_at_end and holding is not None and t == n - 1:
            close_position(t, close, "end_of_data")
            pending_exit = None

        # 4) decisions on today's close (bars 0..t only)
        if holding is not None:
            holding["peak"] = max(holding["peak"], close)
            completed = t - holding["entry_idx"]
            held_bars = completed + 1  # after the next-open fill
            if pending_exit is None and held_bars >= min_hold:
                pending_exit = exit_signal(
                    bars, t, holding["entry_price"], holding["peak"], held_bars, p
                )
        elif pending_exit is None and signal(bars, t, p):
            pending_entry = True

        equity_curve[bar["time_key"]] = (
            cash + holding["qty"] * close * multiplier if holding is not None else cash
        )

    final_equity = next(reversed(equity_curve.values()), cash)
    metrics = _metrics(equity_curve, trades, initial_capital, final_equity)
    if holding:
        metrics["total_net_pnl"] = final_equity - initial_capital
        for cost in ("fees", "slippage", "impact"):
            metrics["total_" + cost] += holding[cost]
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
    prior = initial_capital
    daily = []
    for value in equity_curve.values():
        daily.append(value / prior - 1)
        prior = value
    candidate["daily_returns"] = daily
    return {
        "open_position": holding,
        "pending_entry": pending_entry,
        "pending_exit": pending_exit,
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
        "adjusted_prices": False,
        "calendar_consistent": False,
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

"""Strategy trial ledger: persist a trial, run it through the five-layer gates.

A trial fixes a template, its params, symbols, date range and cost assumptions.
``params``, ``initial_capital``, ``slippage_bps`` and ``impact_bps`` are all
required and never defaulted: a missing template parameter or cost assumption
is refused instead of filled with a code-side value.
``run_trial`` loads daily bars (an injected ``bars_provider`` or the local
Futu history store), runs ``backtest.run_backtest``, builds a gate candidate
from the result and the run's family history, evaluates the five layers with
``gates.evaluate_layers`` and stores one ``strategy_trial_run`` row.

Only explicit validation:gates criteria decide business outcomes. Daily portfolio
returns share one date axis; holding-period benchmarks are matched to fill prices.

L2 reads the whole family's completed run series (losing trials included);
L4 reads ``paper`` when the caller supplies one, otherwise the newest
``paper_trial`` the owner linked to this strategy trial (open positions, closed
trade returns and the derived OOS series). When neither exists the layer is
stored with status ``insufficient`` (its gate gaps say why), not a made-up pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import itertools
import json
import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import fields
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from src.packs.finance.validation import (
    max_drawdown,
    DEFAULT_FEE_SCHEDULE,
    FeeSchedule,
    HkOptionRates,
    HkStockRates,
    UsOptionRates,
    UsStockRates,
    evaluate_layers,
    merge_config,
    run_backtest,
)
from src.packs.finance.validation.backtest import (
    _merge_params,
    _resolve_market,
    instrument,
)
from src.server.services.rotation import (
    decision_time,
    latest_closed,
    select_closed_bars,
)

GATE_POLICY_SCOPE = {"validation": "gates"}
#: Layer gaps that mean "input data is not there", not "the strategy failed".
INSUFFICIENT_GAPS = frozenset(
    {
        "trials_missing",
        "trials_count",
        "trials_length_mismatch",
        "min_periods",
        "paper_missing",
        "benchmark_missing",
        "daily_insufficient",
        "missing_depth",
        "missing_fees",
        "fx_missing",
        "trades_missing",
        "dsr_invalid",
    }
)
_RATE_SECTIONS = {
    "hk_stock": HkStockRates,
    "hk_option": HkOptionRates,
    "us_stock": UsStockRates,
    "us_option": UsOptionRates,
}
_FEE_SCHEDULE_KEYS = frozenset({*_RATE_SECTIONS, "effective_date", "source"})

BarsProvider = Callable[[str, str, str], Any]


class TrialError(Exception):
    """A refused trial operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class TrialForbidden(TrialError):
    def __init__(self, message: str = "Trial belongs to another owner"):
        super().__init__("forbidden", message)


class TrialNotFound(TrialError):
    def __init__(self, message: str = "Trial not found"):
        super().__init__("not_found", message)


class TrialInvalid(TrialError):
    def __init__(self, message: str):
        super().__init__("invalid", message)


def _db():
    from src.server.database import strategy_trials as db

    return db


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid_or_not_found(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        raise TrialNotFound() from None


def family_key(
    template: str, symbols: list[str], start_date: date, end_date: date
) -> str:
    """Stable key of one experiment family: template, symbol set and window."""
    payload = {
        "template": template,
        "symbols": sorted(symbols),
        "start_date": str(start_date),
        "end_date": str(end_date),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fee_value(name: str, value: Any, sample: Any) -> Any:
    if isinstance(sample, Decimal):
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            raise ValueError(f"invalid fee {name}")
        return number
    if isinstance(sample, date):
        return date.fromisoformat(str(value))
    if isinstance(sample, tuple):
        inner = sample[0][0] if sample else None
        out = []
        for pair in value:
            first, second = pair
            out.append(
                (
                    date.fromisoformat(str(first))
                    if isinstance(inner, date)
                    else Decimal(str(first)),
                    Decimal(str(second)),
                )
            )
        return tuple(out)
    return value


def fee_schedule_from_config(fee_config: Mapping[str, Any] | None) -> FeeSchedule:
    """Build a FeeSchedule from a trial's ``fee_config``; empty means default."""
    if not fee_config:
        return DEFAULT_FEE_SCHEDULE
    if not isinstance(fee_config, Mapping):
        raise TrialInvalid("fee_config must be an object")
    unknown = sorted(set(fee_config) - _FEE_SCHEDULE_KEYS)
    if unknown:
        raise TrialInvalid(f"unknown fee_config keys: {unknown}")
    kwargs: dict[str, Any] = {}
    for key in ("effective_date", "source"):
        if key in fee_config and fee_config[key] is not None:
            kwargs[key] = (
                date.fromisoformat(str(fee_config[key]))
                if key == "effective_date"
                else str(fee_config[key])
            )
    for section, rates_cls in _RATE_SECTIONS.items():
        values = fee_config.get(section)
        if values is None:
            continue
        if not isinstance(values, Mapping):
            raise TrialInvalid(f"fee_config.{section} must be an object")
        known = {f.name for f in fields(rates_cls)}
        bad = sorted(set(values) - known)
        if bad:
            raise TrialInvalid(f"unknown fee_config.{section} keys: {bad}")
        defaults = rates_cls()
        converted = {}
        for name, value in values.items():
            sample = getattr(defaults, name)
            try:
                converted[name] = _fee_value(name, value, sample)
            except (TypeError, ValueError, ArithmeticError):
                raise TrialInvalid(
                    f"invalid fee_config.{section}.{name}: {value!r}"
                ) from None
        kwargs[section] = rates_cls(**converted)
    return FeeSchedule(**kwargs)


async def load_gate_config(
    owner_id: str, *, as_of: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """Gate threshold overrides from the owner's active private assets."""
    from src.server.services import policy_evaluator, private_assets

    assets = await private_assets.active_policies(
        owner_id, as_of=as_of, scope=GATE_POLICY_SCOPE
    )
    overrides: dict[str, dict[str, Any]] = {}
    adopted = {}
    for asset in reversed(assets):
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured") or {}
        for layer, values in structured.items():
            if not isinstance(values, Mapping):
                raise TrialInvalid(f"invalid gate configuration: {layer}")
            overrides.setdefault(layer, {}).update(values)
            for key in values:
                adopted[layer, key] = asset
    merge_config(overrides)
    seen = set()
    for asset in adopted.values():
        await policy_evaluator.record_asset_use(
            owner_id, asset, "validation:gates", seen
        )
    return overrides


def _parse_date(value: Any, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise TrialInvalid(f"{field} must be an ISO date") from None


def _normalize_symbols(symbols: Any) -> list[str]:
    if isinstance(symbols, str) or not isinstance(symbols, (list, tuple)):
        raise TrialInvalid("symbols must be a non-empty list")
    out = [str(s).strip() for s in symbols if str(s).strip()]
    if not out or len(out) != len(symbols):
        raise TrialInvalid("symbols must be a non-empty list of codes")
    return list(dict.fromkeys(out))


def _check_fee_bps(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise TrialInvalid(f"{field} must be a number") from None
    if number < 0 or number != number or number in (float("inf"), float("-inf")):
        raise TrialInvalid(f"{field} must be >= 0")
    return number


def validate_trial(data: Mapping[str, Any]) -> dict[str, Any]:
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 200:
        raise TrialInvalid("name must be 1 to 200 characters")
    template = str(data.get("template") or "").strip()
    try:
        params = _merge_params(
            template, data.get("params") if data.get("params") is not None else {}
        )
    except ValueError as exc:
        raise TrialInvalid(str(exc)) from None
    symbols = _normalize_symbols(data.get("symbols"))
    start_date = _parse_date(data.get("start_date"), "start_date")
    end_date = _parse_date(data.get("end_date"), "end_date")
    if end_date < start_date:
        raise TrialInvalid("end_date must not be before start_date")
    raw_benchmark = data.get("benchmark")
    benchmark: str | None = None
    if raw_benchmark is not None and str(raw_benchmark).strip():
        benchmark = str(raw_benchmark).strip()
        if len(benchmark) > 64:
            raise TrialInvalid("benchmark must be at most 64 characters")
    for required in ("initial_capital", "slippage_bps", "impact_bps"):
        if data.get(required) is None:
            raise TrialInvalid(f"{required} is required")
    initial_capital = _check_fee_bps(data["initial_capital"], "initial_capital")
    if initial_capital <= 0:
        raise TrialInvalid("initial_capital must be > 0")
    slippage_bps = _check_fee_bps(data["slippage_bps"], "slippage_bps")
    impact_bps = _check_fee_bps(data["impact_bps"], "impact_bps")
    fee_config = data.get("fee_config", {})
    if not isinstance(fee_config, Mapping):
        raise TrialInvalid("fee_config must be an object")
    fee_config = dict(fee_config)
    try:
        fee_schedule_from_config(fee_config)
        for symbol in symbols:
            _market_of(symbol)
        if benchmark:
            _market_of(benchmark)
    except ValueError as exc:
        raise TrialInvalid(str(exc)) from None
    return dict(
        name=name,
        template=template,
        params=params,
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        fee_config=fee_config,
        slippage_bps=slippage_bps,
        impact_bps=impact_bps,
        benchmark=benchmark,
    )


async def create_trial(
    owner_id: str, data: Mapping[str, Any], *, db_module: Any | None = None
) -> dict[str, Any]:
    db = db_module or _db()
    fields = validate_trial(data)
    key = family_key(
        fields["template"], fields["symbols"], fields["start_date"], fields["end_date"]
    )
    family_id = await db.get_or_create_family(owner_id, key)
    return await db.create_trial(owner_id, **fields, family_id=family_id)


async def _require_trial(db: Any, owner_id: str, trial_id: Any) -> dict[str, Any]:
    tid = _uuid_or_not_found(trial_id)
    row = await db.get_trial(owner_id, tid)
    if row is not None:
        return row
    owner = await db.trial_owner(tid)
    if owner is not None and owner != owner_id:
        raise TrialForbidden()
    raise TrialNotFound()


async def list_trials(
    owner_id: str,
    *,
    state: str | None = None,
    limit: int = 100,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_trials(
        owner_id, state=state, limit=max(1, min(limit, 500))
    )


async def get_trial(
    owner_id: str,
    trial_id: Any,
    *,
    db_module: Any | None = None,
) -> dict[str, Any]:
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    trial["runs"] = await db.list_runs(owner_id, trial["id"])
    return trial


async def _default_bars_provider(
    symbol: str, start: str, end: str, *, as_of: datetime, intraday=False
) -> list[dict]:
    from mcp_servers.futu_opend import history_store

    market = _market_of(symbol)
    code = (
        symbol
        if symbol.upper().startswith(market + ".")
        else f"{market}.{symbol.rsplit('.', 1)[0]}"
    )
    if intraday:
        rows = await asyncio.to_thread(
            history_store.load_bars,
            code,
            start,
            end,
            ktype="K_1M",
            autype="QFQ",
            as_of=as_of,
        )
        return [dict(row, autype="QFQ") for row in rows]
    return await asyncio.to_thread(
        history_store.load_bars, code, start, end, as_of=as_of
    )


async def _fetch_bars(
    provider: BarsProvider,
    symbol: str,
    start: str,
    end: str,
    at: datetime,
    intraday=False,
) -> list[dict]:
    market = _market_of(symbol)
    _, last = latest_closed(market, at)
    end = min(end, last.isoformat())
    if end < start:
        return []
    if provider is _default_bars_provider:
        value = await provider(symbol, start, end, as_of=at, intraday=intraday)
    else:
        value = await asyncio.to_thread(provider, symbol, start, end)
        if inspect.isawaitable(value):
            value = await value
    rows = [bar for bar in value if start <= str(bar["time_key"])[:10] <= end]
    ref = instrument(symbol)
    if any(
        (row.get("currency") and row["currency"] != ref.currency)
        or (row.get("market") and row["market"] != market)
        for row in rows
    ):
        raise TrialInvalid(f"{symbol}: bar market or currency mismatch")
    return list(select_closed_bars(rows, at, market=market))


def _market_of(code: str) -> str:
    return _resolve_market(code, None)


def _bars_adjusted(bars: list[dict]) -> bool:
    modes = {str(b.get("autype") or "").lower() for b in bars}
    versions = {b.get("adjustment_version") for b in bars}
    return len(modes) == 1 and modes <= {"qfq", "hfq"} and len(versions) == 1


def _buy_and_hold_return(bars: list[dict]) -> float | None:
    """Close-to-close return over the trial window; None when unusable."""
    closes: list[float] = []
    for bar in bars:
        value = bar.get("close")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        closes.append(number)
    if len(closes) < 2 or closes[0] <= 0:
        return None
    return closes[-1] / closes[0] - 1.0


def _benchmark_code(
    symbol: str,
    *,
    benchmark_by_market: Mapping[str, str] | None,
    trial_benchmark: str | None,
) -> str | None:
    """Benchmark code for a symbol's market, or None for same-symbol buy&hold."""
    market = _market_of(symbol)
    if benchmark_by_market and benchmark_by_market.get(market):
        return str(benchmark_by_market[market]).strip()
    if trial_benchmark:
        return str(trial_benchmark).strip()
    return None


def _merge_metrics(
    runs: list[tuple[str, dict[str, Any]]], initial_capital: float
) -> dict[str, Any]:
    """Combine per-symbol backtest metrics (capital split equally per symbol)."""
    if len(runs) == 1:
        return dict(runs[0][1])
    total_trades = sum(m["n_trades"] for _, m in runs)
    total_pnl = sum(m["total_net_pnl"] for _, m in runs)
    wins = sum(round(m["win_rate"] * m["n_trades"]) for _, m in runs)
    return {
        "n_trades": total_trades,
        "total_return": total_pnl / initial_capital if initial_capital else 0.0,
        "final_equity": initial_capital + total_pnl,
        "win_rate": wins / total_trades if total_trades else 0.0,
        "mean_gross_return": (
            sum(m["mean_gross_return"] * m["n_trades"] for _, m in runs) / total_trades
            if total_trades
            else 0.0
        ),
        "mean_net_return": (
            sum(m["mean_net_return"] * m["n_trades"] for _, m in runs) / total_trades
            if total_trades
            else 0.0
        ),
        "total_net_pnl": total_pnl,
        "total_fees": sum(m["total_fees"] for _, m in runs),
        "total_slippage": sum(m["total_slippage"] for _, m in runs),
        "total_impact": sum(m["total_impact"] for _, m in runs),
        "per_symbol": {symbol: m for symbol, m in runs},
    }


def _mark_layers(result: Mapping[str, Any]) -> dict[str, Any]:
    """Each layer's gate result plus status pass/insufficient/fail."""
    layers: dict[str, Any] = {}
    insufficient: list[str] = []
    for name in ("L0", "L1", "L2", "L3", "L4"):
        layer = dict(result[name])
        if layer.get("passed"):
            status = "pass"
        elif layer.get("measurement_only") and not layer["gaps"]:
            status = "measurement_only"
        elif set((layer.get("gaps") or {})) & INSUFFICIENT_GAPS:
            status = "insufficient"
            insufficient.append(name)
        else:
            status = "fail"
        layer["status"] = status
        layers[name] = layer
    layers["passed"] = bool(result.get("passed"))
    layers["insufficient_layers"] = insufficient
    return layers


def _verdict(layers: Mapping[str, Any]) -> dict[str, Any]:
    reasons = [
        reason
        for name in ("L0", "L1", "L2", "L3", "L4")
        for reason in layers[name].get("reasons", [])
    ]
    passed = bool(layers.get("passed"))
    return {
        "overall": "pass"
        if passed
        else "fail"
        if any(
            layers[name]["status"] == "fail" for name in ("L0", "L1", "L2", "L3", "L4")
        )
        else "insufficient"
        if layers["insufficient_layers"]
        else "measurement_only",
        "passed": passed,
        "reasons": reasons,
        "insufficient_layers": list(layers.get("insufficient_layers", [])),
    }


def _portfolio_daily(
    curves: dict[str, dict[str, float]], initial: float
) -> dict[str, float]:
    # Equal initial sleeves. Unchanged marks on a venue holiday contribute zero.
    values = dict.fromkeys(curves, initial / len(curves))
    previous = initial
    daily = {}
    for day in sorted(set().union(*curves.values())):
        for symbol, curve in curves.items():
            if day in curve:
                values[symbol] = curve[day]
        equity = sum(values.values())
        daily[day] = equity / previous - 1
        previous = equity
    return daily


def _match_benchmark(trades, benchmark, calendar):
    by_day = {str(bar["time_key"])[:10]: bar for bar in benchmark}
    missing = []
    for trade in trades:
        entry, exit_ = str(trade["entry_time"])[:10], str(trade["exit_time"])[:10]
        day = date.fromisoformat(exit_)
        while day.isoformat() > entry and day.isoformat() in by_day:
            day = calendar.previous_session(day)
        field = "close" if trade["exit_reason"] == "end_of_data" else "open"
        start = by_day.get(entry, {}).get("open")
        end = by_day.get(exit_, {}).get(field)
        if day.isoformat() != entry or not all(
            type(x) in (float, int) and math.isfinite(x) and x > 0 for x in (start, end)
        ):
            missing.append(
                f"{entry} open to {exit_} {field}: missing benchmark prices or sessions"
            )
        else:
            trade["benchmark_return"] = end / start - 1
    return missing


async def run_trial(
    owner_id: str,
    trial_id: Any,
    bars_provider: BarsProvider | None = None,
    *,
    paper: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    benchmark_by_market: Mapping[str, str] | None = None,
    as_of: datetime | None = None,
    db_module: Any | None = None,
    _batch=None,
) -> dict[str, Any]:
    """Run one trial through the backtest and five-layer gates, storing the run.

    A run that fails (bars, backtest or gate error) is stored with status
    ``failed`` and its error text, and returned; only a missing or foreign
    trial raises.

    L1 uses each fill's open-to-open (terminal open-to-close) benchmark return.
    The full-window buy-and-hold metric is descriptive only.
    """
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    tid = trial["id"]
    now = _now()
    if as_of is not None and (as_of.utcoffset() is None or as_of > now):
        raise TrialInvalid("as_of must be timezone aware and no later than now")
    at = (as_of or now).astimezone(UTC)
    run = await db.start_run(owner_id, tid)
    try:
        provider = bars_provider or _default_bars_provider
        start, end = str(trial["start_date"]), str(trial["end_date"])
        schedule = fee_schedule_from_config(trial["fee_config"])
        capital = float(trial["initial_capital"])
        symbols = list(trial["symbols"])
        per_symbol_capital = capital / len(symbols)
        results: list[tuple[str, dict[str, Any]]] = []
        trades: list[dict[str, Any]] = []
        curves = {}
        open_positions = {}
        sources = []
        benchmarks = {}
        basis, gaps, window_returns = {}, {}, []
        adjusted = consistent = True
        future_fields = set()
        version = hashlib.sha256()
        inputs = {
            k: trial[k]
            for k in (
                "template",
                "params",
                "fee_config",
                "initial_capital",
                "slippage_bps",
                "impact_bps",
                "start_date",
                "end_date",
            )
        }
        version.update(json.dumps(inputs, default=str, sort_keys=True).encode())
        version.update(repr(schedule).encode())
        for symbol in sorted(symbols):
            market = _market_of(symbol)
            calendar, last = latest_closed(market, at)
            bars = await _fetch_bars(
                provider, symbol, start, end, at, trial["template"] == "orb"
            )
            if not bars:
                raise TrialInvalid(f"{symbol}: no closed bars by {at.isoformat()}")
            last_day = date.fromisoformat(str(bars[-1]["time_key"])[:10])
            expected = min(last, trial["end_date"])
            if not calendar.is_trading_day(expected):
                expected = calendar.previous_session(expected)
            adjusted &= _bars_adjusted(bars)
            days = [date.fromisoformat(str(bar["time_key"])[:10]) for bar in bars]
            if trial["template"] == "orb":
                days = list(dict.fromkeys(days))
            consistent &= (
                last_day == expected
                and calendar.previous_session(days[0]) < trial["start_date"]
                and all(
                    calendar.previous_session(today) == prev
                    for prev, today in zip(days, days[1:])
                )
            )
            close_time = datetime.fromtimestamp(
                calendar.session_close_ms(last_day) / 1000, UTC
            )
            for bar in bars:
                future_fields.update(bar.get("future_fields") or [])
                if bar.get("available_at"):
                    close_time = max(close_time, decision_time(bar["available_at"]))
            sources.append(
                dict(
                    symbol=symbol,
                    name="futu_opend.history_kline"
                    if bars_provider is None
                    else "bars_provider",
                    source_time=close_time.isoformat(),
                    decision_time=at.isoformat(),
                    adjustment_version=bars[-1].get("adjustment_version"),
                    currency=instrument(symbol).currency,
                    market=market,
                    autype=bars[-1].get("autype"),
                )
            )
            version.update(symbol.encode())
            version.update(json.dumps(bars, sort_keys=True, default=str).encode())
            result = await asyncio.to_thread(
                run_backtest,
                bars,
                trial["template"],
                trial["params"],
                initial_capital=per_symbol_capital,
                fee_schedule=schedule,
                slippage_bps=float(trial["slippage_bps"]),
                impact_bps=float(trial["impact_bps"]),
                code=symbol,
                candidate_id=tid,
                settle_at_end=trial["end_date"] <= last,
            )
            if result["open_position"]:
                open_positions[symbol] = result["open_position"]
            results.append((symbol, result["metrics"]))
            curves[symbol] = {str(k)[:10]: v for k, v in result["equity_curve"].items()}
            for trade in result["trades"]:
                trade["currency"] = sources[-1]["currency"]
            trades.extend(result["trades"])
            bench = (
                _benchmark_code(
                    symbol,
                    benchmark_by_market=benchmark_by_market,
                    trial_benchmark=trial.get("benchmark"),
                )
                or symbol
            )
            basis[symbol] = f"buy_and_hold:{bench}"
            try:
                if (
                    _market_of(bench) != market
                    or instrument(bench).currency != instrument(symbol).currency
                ):
                    raise ValueError("benchmark market or currency mismatch")
                if bench == symbol:
                    series = bars
                else:
                    if bench not in benchmarks:
                        benchmarks[bench] = await _fetch_bars(
                            provider, bench, start, end, at, trial["template"] == "orb"
                        )
                    series = benchmarks[bench]
                if not series:
                    raise ValueError("no closed benchmark series")
                if trial["template"] == "orb":
                    if not _bars_adjusted(series):
                        raise ValueError("unadjusted benchmark")
                    minute_prices = {str(b["time_key"]): b for b in series}
                    if len(minute_prices) != len(series):
                        raise ValueError("duplicate benchmark minute")
                    for trade in result["trades"]:
                        field = (
                            "close" if trade["exit_reason"] == "end_of_data" else "open"
                        )
                        trade["benchmark_return"] = (
                            minute_prices[str(trade["exit_time"])][field]
                            / minute_prices[str(trade["entry_time"])]["open"]
                            - 1
                        )
                    continue
                if not _bars_adjusted(series) or len(
                    {str(x["time_key"])[:10] for x in series}
                ) != len(series):
                    raise ValueError("unadjusted or duplicate benchmark sessions")
                missing = _match_benchmark(result["trades"], series, calendar)
                if missing:
                    gaps[symbol] = missing
                if [str(x["time_key"])[:10] for x in series] == list(curves[symbol]):
                    window = _buy_and_hold_return(series)
                    if window is not None:
                        window_returns.append(window)
            except Exception as exc:
                gaps[symbol] = [f"{bench}: {exc}"]
        daily = _portfolio_daily(curves, capital)
        metrics = _merge_metrics(results, capital)
        currencies = {source["currency"] for source in sources}
        metrics["currencies"] = sorted(currencies)
        if len(currencies) > 1:
            # Equal-weight local returns are an index, not spendable cross-currency cash.
            metrics["return_basis"] = "equal initial weights, local returns, no FX"
            for field in (
                "total_net_pnl",
                "final_equity",
                "total_fees",
                "total_slippage",
                "total_impact",
            ):
                metrics[field] = None
        key = version.hexdigest()
        metrics.update(
            version=key,
            decision_time=at.isoformat(),
            sources=sources,
            daily_returns=daily,
            open_positions=open_positions,
            strategy_returns=list(daily.values()),
            max_drawdown=max_drawdown(list(daily.values())),
            benchmark_basis=basis,
            benchmark_missing=list(gaps),
            benchmark_gaps=gaps,
            benchmark_return=sum(window_returns) / len(symbols)
            if len(window_returns) == len(symbols)
            else None,
        )
        history = (
            await db.list_family_series(trial["family_id"], as_of=at)
            if trial.get("family_id")
            else []
        )
        candidate = dict(
            id=tid,
            trades=trades,
            daily_returns=list(daily.values()),
            data=dict(
                source_time=max(x["source_time"] for x in sources),
                decision_time=at.isoformat(),
                adjusted_prices=adjusted,
                calendar_consistent=consistent,
                future_fields=sorted(future_fields),
                sources=sources,
            ),
        )
        if paper is None and as_of is None:
            from src.server.services import paper_trials

            paper = await paper_trials.linked_candidate(owner_id, tid, version=key)
        if paper:
            candidate["paper"] = dict(paper)
        gate_config = (
            config if config is not None else await load_gate_config(owner_id, as_of=at)
        )
        metrics["gate_config"] = gate_config
        metrics["fee_schedule"] = {
            "source": schedule.source,
            "effective_date": str(schedule.effective_date),
            "mode": "estimated",
        }
        item = (trial, run, metrics, candidate, history)
        if _batch is not None:
            _batch.append(item)
            return run
    except Exception as exc:
        return await db.finish_run(
            owner_id,
            run["id"],
            status="failed",
            metrics={},
            layers={},
            verdict={},
            error=f"{type(exc).__name__}: {exc}",
            finished_at=_now(),
        )
    return await _evaluate(owner_id, db, item, [item], 1)


async def _evaluate(owner_id, db, item, batch, attempts):
    trial, run, metrics, candidate, history = item
    try:
        versions = {row["version"]: row["daily"] for row in history}
        versions.update((m["version"], m["daily_returns"]) for _, _, m, _, _ in batch)
        daily = metrics["daily_returns"]
        common = sorted(set(daily).intersection(*versions.values()))
        metrics.update(
            attempts=len(history) + attempts,
            common_days=common,
            parameter_versions=len(versions),
            failed_series=attempts - len(batch),
        )
        candidate.update(
            trials=[[column[d] for d in common] for column in versions.values()],
            strategy_returns=[daily[d] for d in common],
        )
        result = await asyncio.to_thread(
            evaluate_layers, candidate, metrics["gate_config"]
        )
        layers = _mark_layers(result)
        verdict = _verdict(layers)
        json.dumps([metrics, layers, verdict], allow_nan=False)
    except Exception as exc:
        return await db.finish_run(
            owner_id,
            run["id"],
            status="failed",
            metrics={},
            layers={},
            verdict={},
            error=f"{type(exc).__name__}: {exc}",
            finished_at=_now(),
        )
    row = await db.finish_run(
        owner_id,
        run["id"],
        status="completed",
        metrics=metrics,
        layers=layers,
        verdict=verdict,
        error=None,
        finished_at=_now(),
    )

    if verdict["passed"] is True:
        try:
            await propose_once(
                owner_id,
                kind="strategy_version",
                title=trial["name"],
                structured={
                    k: trial[k]
                    for k in (
                        "template",
                        "params",
                        "symbols",
                        "fee_config",
                        "initial_capital",
                        "slippage_bps",
                        "impact_bps",
                    )
                },
                scope={"family": trial["family_id"], "version": metrics["version"]},
                evidence=[
                    {
                        "run_id": run["id"],
                        "family_id": trial["family_id"],
                        "version": metrics["version"],
                    }
                ],
            )
        except Exception as exc:
            row["proposal_error"] = str(exc)
    return row


async def run_sweep(
    owner_id,
    trial,
    grid,
    *,
    bars_provider=None,
    config=None,
    db_module=None,
    paper_account_id=None,
    rotation_id=None,
):
    if rotation_id is not None:
        from src.server.database import rotation

        source = await rotation.get_run(owner_id, rotation_id)
        if not source or source["status"] != "done" or "symbols" in trial:
            raise TrialInvalid("supply a completed rotation instead of symbols")
        symbols = [item["code"] for item in source["items"] if item["rank"] is not None]
        start = _parse_date(trial["start_date"], "start_date")
        for symbol in symbols:
            calendar, _ = latest_closed(_market_of(symbol), _now())
            session = calendar.session_open_ms(start)
            if session is None or session <= source["created_at"].timestamp() * 1000:
                raise TrialInvalid("rotation must precede the first trial session")
        trial = dict(trial, symbols=symbols)
    if not grid or any(
        not isinstance(values, list) or not values for values in grid.values()
    ):
        raise TrialInvalid("grid requires nonempty value lists")
    db = db_module or _db()
    specs = [
        dict(
            trial,
            params={**trial.get("params", {}), **dict(zip(grid, values, strict=True))},
        )
        for values in itertools.product(*grid.values())
    ]
    for spec in specs:
        validate_trial(spec)
    batch = []
    rows = []
    at = _now()
    gates = config if config is not None else await load_gate_config(owner_id, as_of=at)
    for spec in specs:
        stored = await create_trial(owner_id, spec, db_module=db)
        rows.append(
            await run_trial(
                owner_id,
                stored["id"],
                bars_provider,
                config=gates,
                as_of=at,
                db_module=db,
                _batch=batch,
            )
        )
    if rotation_id is not None:
        for item in batch:
            item[2]["rotation_id"] = rotation_id
    by_id = {item[1]["id"]: item for item in batch}
    for i, run in enumerate(rows):
        if run["id"] in by_id:
            rows[i] = await _evaluate(owner_id, db, by_id[run["id"]], batch, len(rows))
    if paper_account_id is not None:
        from src.server.services import paper_trials

        for row in rows:
            if row["status"] != "completed" or not all(
                row["layers"][k]["passed"] for k in ("L0", "L1", "L2", "L3")
            ):
                continue
            stored = by_id[row["id"]][0]
            paper = await paper_trials.create_trial(
                owner_id,
                dict(
                    name=stored["name"],
                    template=stored["template"],
                    params=stored["params"],
                    symbols=stored["symbols"],
                    account_id=str(paper_account_id),
                    strategy_trial_id=stored["id"],
                ),
                strategy_version=row["metrics"]["version"],
                db_module=db_module,
            )
            row["paper_trial_id"] = paper["id"]
    return rows


async def propose_once(owner_id, scope, **proposal):
    """Serialize concurrent proposals for the same immutable evidence."""
    from src.server.database.pool import get_db_connection
    from src.server.services import private_assets

    key = json.dumps([owner_id, scope], sort_keys=True)
    async with get_db_connection() as conn, conn.transaction():
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,)
        )
        cur = await conn.execute(
            "SELECT 1 FROM private_asset WHERE owner_id=%s AND scope=%s::jsonb AND created_by='system'",
            (owner_id, json.dumps(scope)),
        )
        if not await cur.fetchone():
            return await private_assets.create_proposal(
                owner_id, created_by="system", scope=scope, **proposal
            )

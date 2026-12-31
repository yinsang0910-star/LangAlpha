"""Strategy trial ledger: persist a trial, run it through the five-layer gates.

A trial fixes a template, its params, symbols, date range and cost assumptions.
``params``, ``initial_capital``, ``slippage_bps`` and ``impact_bps`` are all
required and never defaulted: a missing template parameter or cost assumption
is refused instead of filled with a code-side value.
``run_trial`` loads daily bars (an injected ``bars_provider`` or the local
Futu history store), runs ``backtest.run_backtest``, builds a gate candidate
from the result and the run's family history, evaluates the five layers with
``gates.evaluate_layers`` and stores one ``strategy_trial_run`` row.

Gate thresholds come from ``gates.DEFAULT_CONFIG`` (via ``evaluate_layers``)
unless the owner's active private assets override them: scope
``{"validation": "gates"}``, structured as ``{"L1": {...}, "L2": {...}}``.
No business threshold is hardcoded here and no trial is auto-promoted.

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
import json
import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import fields
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from src.packs.finance.validation import (
    DEFAULT_CONFIG,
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
from src.packs.finance.validation.backtest import TEMPLATE_PARAMS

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
    }
)
#: States a run may move between; later states (paper/promoted/rejected/retired)
#: are left alone so a rerun never demotes a trial a person already moved on.
_RUN_MANAGED_STATES = frozenset({"draft", "backtesting", "validated"})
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
        return Decimal(str(value))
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
    from src.server.services import private_assets

    assets = await private_assets.active_policies(
        owner_id, as_of=as_of, scope=GATE_POLICY_SCOPE
    )
    overrides: dict[str, dict[str, Any]] = {}
    for asset in reversed(assets):
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured") or {}
        for layer, values in structured.items():
            if layer not in DEFAULT_CONFIG or not isinstance(values, Mapping):
                continue
            merged = dict(overrides.get(layer, {}))
            merged.update({k: v for k, v in values.items() if k in DEFAULT_CONFIG[layer]})
            try:
                merge_config({layer: merged})
            except (TypeError, ValueError):
                continue
            overrides[layer] = merged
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


def _validate_params(template: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    if template not in TEMPLATE_PARAMS:
        raise TrialInvalid(
            f"unknown template {template!r}; expected one of {sorted(TEMPLATE_PARAMS)}"
        )
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise TrialInvalid("params must be an object")
    params = dict(params)
    unknown = sorted(set(params) - TEMPLATE_PARAMS[template])
    if unknown:
        raise TrialInvalid(f"unknown params for template {template!r}: {unknown}")
    missing = sorted(TEMPLATE_PARAMS[template] - set(params))
    if missing:
        raise TrialInvalid(f"missing params for template {template!r}: {missing}")
    return params


def _check_fee_bps(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise TrialInvalid(f"{field} must be a number") from None
    if number < 0 or number != number or number in (float("inf"), float("-inf")):
        raise TrialInvalid(f"{field} must be >= 0")
    return number


async def create_trial(
    owner_id: str,
    data: Mapping[str, Any],
    *,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Create a draft trial in its experiment family."""
    db = db_module or _db()
    name = str(data.get("name") or "").strip()
    if not name:
        raise TrialInvalid("name is required")
    template = str(data.get("template") or "").strip()
    params = _validate_params(template, data.get("params"))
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
    fee_config = data.get("fee_config") or {}
    if not isinstance(fee_config, Mapping):
        raise TrialInvalid("fee_config must be an object")
    fee_config = dict(fee_config)
    fee_schedule_from_config(fee_config)  # reject malformed assumptions at create
    key = family_key(template, symbols, start_date, end_date)
    family_id = await db.get_or_create_family(owner_id, key)
    return await db.create_trial(
        owner_id,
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
        family_id=family_id,
    )


async def _require_trial(
    db: Any, owner_id: str, trial_id: Any
) -> dict[str, Any]:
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


async def _default_bars_provider(symbol: str, start: str, end: str) -> list[dict]:
    from mcp_servers.futu_opend import history_store

    rows = await asyncio.to_thread(history_store.load_bars, symbol, start, end)
    # load_bars requests K_DAY/QFQ; older cache rows may omit the stamps.
    return [
        {
            **row,
            "autype": row.get("autype") or "QFQ",
            "ktype": row.get("ktype") or "K_DAY",
        }
        if isinstance(row, Mapping)
        else row
        for row in rows
    ]


async def _fetch_bars(
    provider: BarsProvider, symbol: str, start: str, end: str
) -> list[dict]:
    value = provider(symbol, start, end)
    if inspect.isawaitable(value):
        value = await value
    return list(value)


def _market_of(code: str) -> str:
    """Market of a trial code; mirrors backtest's HK default for bare codes."""
    upper = str(code).strip().upper()
    if upper.endswith(".US") or upper.startswith("US."):
        return "US"
    return "HK"


def _bar_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _bars_adjusted(bars: list[dict]) -> bool:
    """True only when every bar declares a split/dividend adjusted series."""
    if not bars:
        return False
    return all(
        isinstance(bar, Mapping)
        and str(bar.get("autype") or "").strip().lower() in ("qfq", "hfq")
        for bar in bars
    )


def _bars_calendar_consistent(bars: list[dict], code: str) -> bool:
    """Every bar date is a session on the code's market calendar, ascending."""
    if not bars:
        return False
    cal_id = {"HK": "XHKG", "US": "XNYS"}.get(_market_of(code))
    if cal_id is None:
        return False
    try:
        from market_protocol.calendars import get_calendar

        calendar = get_calendar(cal_id)
    except Exception:
        return False
    previous: date | None = None
    try:
        for bar in bars:
            stamp = _bar_time(bar.get("time_key"))
            if stamp is None:
                return False
            day = stamp.date()
            if previous is not None and day <= previous:
                return False
            previous = day
            if not calendar.is_trading_day(day):
                return False
    except Exception:
        return False
    return True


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
    if trial_benchmark and _market_of(trial_benchmark) == market:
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
        "max_drawdown": max((m["max_drawdown"] for _, m in runs), default=0.0),
        "win_rate": wins / total_trades if total_trades else 0.0,
        "mean_gross_return": (
            sum(m["mean_gross_return"] * m["n_trades"] for _, m in runs)
            / total_trades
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
        "overall": "pass" if passed else "fail",
        "passed": passed,
        "reasons": reasons,
        "insufficient_layers": list(layers.get("insufficient_layers", [])),
    }


async def run_trial(
    owner_id: str,
    trial_id: Any,
    bars_provider: BarsProvider | None = None,
    *,
    paper: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    benchmark_by_market: Mapping[str, str] | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Run one trial through the backtest and five-layer gates, storing the run.

    A run that fails (bars, backtest or gate error) is stored with status
    ``failed`` and its error text, and returned; only a missing or foreign
    trial raises.

    Candidate provenance / L0: ``data`` is filled from the bars actually used
    (last bar time as ``source_time``, run time as ``decision_time``,
    ``adjusted_prices`` only when every bar declares QFQ/HFQ, and
    ``calendar_consistent`` checked against the market's trading calendar).
    L1 benchmark: same-window buy&hold close-to-close return, in the symbol's
    currency. The code is ``benchmark_by_market[market]``, else the trial's
    ``benchmark`` when it is on the same market, else the symbol itself (equal
    weight across symbols). A missing benchmark leaves ``benchmark_return``
    unset so L1 reports ``benchmark_missing`` (insufficient), never 0.
    """
    db = db_module or _db()
    trial = await _require_trial(db, owner_id, trial_id)
    tid = trial["id"]
    now = _now()
    run = await db.start_run(owner_id, tid)
    if trial["state"] in _RUN_MANAGED_STATES:
        await db.set_trial_state(owner_id, tid, "backtesting", at=now)
        trial["state"] = "backtesting"
    try:
        provider = bars_provider or _default_bars_provider
        start, end = str(trial["start_date"]), str(trial["end_date"])
        schedule = fee_schedule_from_config(trial["fee_config"])
        capital = float(trial["initial_capital"])
        symbols = list(trial["symbols"])
        per_symbol_capital = capital / len(symbols)
        results: list[tuple[str, dict[str, Any]]] = []
        trades: list[dict[str, Any]] = []
        candidate: dict[str, Any] = {}
        decision_time = now
        decision_iso = decision_time.isoformat()
        provider_name = (
            "futu_opend.history_kline"
            if provider is _default_bars_provider
            else f"bars_provider:{getattr(provider, '__name__', 'anonymous')}"
        )
        sources: list[dict[str, Any]] = []
        latest_source_time: str | None = None
        latest_source_dt: datetime | None = None
        adjusted_all = True
        calendar_all = True
        benchmark_cache: dict[str, list[dict]] = {}
        benchmark_values: list[float] = []
        benchmark_basis: dict[str, str] = {}
        benchmark_missing: list[str] = []
        trial_benchmark = trial.get("benchmark")
        for symbol in symbols:
            fetched = await _fetch_bars(provider, symbol, start, end)
            # The trial window bounds the data actually used, whatever the provider returns.
            bars = [
                bar
                for bar in fetched
                if isinstance(bar, Mapping)
                and start <= str(bar.get("time_key") or "")[:10] <= end
            ]
            last_key = bars[-1].get("time_key") if bars else None
            last_dt = _bar_time(last_key)
            sources.append(
                {
                    "name": provider_name,
                    "symbol": symbol,
                    "source_time": last_key,
                    "decision_time": decision_iso,
                }
            )
            if last_dt is not None and (
                latest_source_dt is None or last_dt > latest_source_dt
            ):
                latest_source_dt = last_dt
                latest_source_time = str(last_key)
            adjusted_all = adjusted_all and _bars_adjusted(bars)
            calendar_all = calendar_all and _bars_calendar_consistent(bars, symbol)

            bench_code = _benchmark_code(
                symbol,
                benchmark_by_market=benchmark_by_market,
                trial_benchmark=(
                    str(trial_benchmark) if trial_benchmark else None
                ),
            )
            if bench_code and bench_code.upper() != str(symbol).strip().upper():
                cached = benchmark_cache.get(bench_code.upper())
                if cached is None:
                    try:
                        raw = await _fetch_bars(provider, bench_code, start, end)
                        cached = [
                            bar
                            for bar in raw
                            if isinstance(bar, Mapping)
                            and start <= str(bar.get("time_key") or "")[:10] <= end
                        ]
                    except Exception:
                        cached = []
                    benchmark_cache[bench_code.upper()] = cached
                bench_bars = cached
                benchmark_basis[symbol] = f"buy_and_hold:{bench_code}"
            else:
                bench_bars = bars
                benchmark_basis[symbol] = f"buy_and_hold:{symbol}"
            bench_return = _buy_and_hold_return(bench_bars)
            if bench_return is None:
                benchmark_missing.append(symbol)
            else:
                benchmark_values.append(bench_return)

            result = run_backtest(
                bars,
                trial["template"],
                trial["params"],
                initial_capital=per_symbol_capital,
                fee_schedule=schedule,
                slippage_bps=float(trial["slippage_bps"]),
                impact_bps=float(trial["impact_bps"]),
                code=symbol,
                candidate_id=tid,
            )
            results.append((symbol, result["metrics"]))
            trades.extend(result["trades"])
            if not candidate:
                candidate = dict(result["candidate"])
        metrics = _merge_metrics(results, capital)
        strategy_returns = [float(t["net_return"]) for t in trades]
        metrics["strategy_returns"] = strategy_returns
        candidate["data"] = {
            "source_time": latest_source_time,
            "decision_time": decision_iso,
            "adjusted_prices": adjusted_all,
            "calendar_consistent": calendar_all,
            "future_fields": [],
            "sources": sources,
        }
        metrics["benchmark_basis"] = benchmark_basis
        metrics["benchmark_missing"] = benchmark_missing
        if len(benchmark_values) == len(symbols) and symbols:
            benchmark_return = sum(benchmark_values) / len(benchmark_values)
            candidate["benchmark_return"] = benchmark_return
            metrics["benchmark_return"] = benchmark_return
        else:
            candidate.pop("benchmark_return", None)
            metrics["benchmark_return"] = None

        series: list[list[float]] = []
        if trial.get("family_id"):
            series = await db.list_family_series(trial["family_id"])
        if strategy_returns:
            series.append(strategy_returns)
        series = [s for s in series if s]
        candidate["id"] = tid
        candidate["trades"] = trades
        candidate["strategy_returns"] = strategy_returns
        if len(series) >= 1:
            candidate["trials"] = series
        if paper is None:
            from src.server.services import paper_trials

            paper = await paper_trials.linked_candidate(owner_id, tid)
        if paper:
            candidate["paper"] = dict(paper)

        gate_config = config if config is not None else await load_gate_config(owner_id)
        result = evaluate_layers(candidate, gate_config)
        layers = _mark_layers(result)
        verdict = _verdict(layers)
        finished = _now()
        stored = await db.finish_run(
            owner_id,
            run["id"],
            status="completed",
            metrics=metrics,
            layers=layers,
            verdict=verdict,
            error=None,
            finished_at=finished,
        )
        if verdict["passed"]:
            new_state = "validated"
        else:
            new_state = "backtesting"
        if trial["state"] in _RUN_MANAGED_STATES and new_state != trial["state"]:
            await db.set_trial_state(owner_id, tid, new_state, at=finished)
        return stored
    except Exception as exc:  # stored, so a failed attempt stays visible
        finished = _now()
        return await db.finish_run(
            owner_id,
            run["id"],
            status="failed",
            metrics={},
            layers={},
            verdict={},
            error=f"{type(exc).__name__}: {exc}",
            finished_at=finished,
        )

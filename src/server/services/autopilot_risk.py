"""Runtime risk overlay for autopilot: config-driven, unconfigured = pass-through.

运行时风控薄层 / runtime risk overlay:
- Reads the owner's active private asset with scope ``{"risk": "limits"}``
  (``structured``), or an explicit ``config`` (tests / callers). Every limit is
  optional; missing or empty config means no interception at all and the cycle
  records ``risk: unconfigured``. No threshold or default is hardcoded here.
- Not a replacement for authorization: ``policy_evaluator`` still runs on
  every order the cycle produces, risk-triggered SELLs included.

Config shape / 配置形状 (unknown keys rejected; all keys optional, at least one
must be set to be "configured"; percentages are fractions, 0.05 = 5%):
```json
{
  "stop_loss_pct": 0.05,          // held position P&L <= -0.05 -> SELL
  "take_profit_pct": 0.20,        // held position P&L >= 0.20 -> SELL
  "max_holding_days": 30,         // held >= 30 natural days -> SELL
  "daily_drawdown_pct": 0.03,     // day equity vs day-open drawdown >= 3% -> skip new BUY (SELL allowed)
  "max_drawdown_pct": 0.10,       // equity vs recorded peak drawdown >= 10% -> skip new BUY
  "max_drawdown_halt_all": false  // true: any drawdown breach (daily or max) also skips every SELL ("halt all"); works with either threshold, without one it is noted as ineffective
}
```

Data sources / 数据来源:
- Positions: ``positions`` rows (``code``, ``qty``, ``cost_price``, optional
  ``opened_at``) as returned by the broker / ledger ``broker_position``. A
  missing cost price or opened date falls back to ``position_entries``
  (``symbol -> {"cost_price": ..., "opened_at": ...}`` or a bare cost price).
  No cost price -> stop-loss / take-profit skipped for that symbol with a
  note; no opened date -> holding-days skipped with a note. Never guessed.
- Equity: ``equity_series``, chronological ``{"date": ..., "equity": ...}``
  points (e.g. from ledger ``broker_snapshot``). The last point dated on or
  before ``as_of`` is current equity, the peak is the series max, day-open is
  the first point dated ``as_of``. No series / no point for ``as_of`` -> the
  drawdown rule is skipped with a note; the other rules still apply.
- Prices: ``snapshots`` (``code``, ``last_price``), same as rotation.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any

from src.server.services import ledger, policy_evaluator

RISK_SCOPE = {"risk": "limits"}
_PCT_KEYS = ("stop_loss_pct", "take_profit_pct", "daily_drawdown_pct", "max_drawdown_pct")
_CONFIG_KEYS = frozenset({*_PCT_KEYS, "max_holding_days", "max_drawdown_halt_all"})


class RiskInvalid(Exception):
    """A malformed risk config; never guessed around."""


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _date(value: Any, market: str = "") -> date | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    if isinstance(value, datetime):
        return (
            value.astimezone(ledger.exchange_zone(market)) if value.tzinfo else value
        ).date()
    return value if isinstance(value, date) else None


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and normalize a risk config; ``{}`` means unconfigured."""
    if not isinstance(config, Mapping):
        raise RiskInvalid("risk config must be an object")
    unknown = sorted(set(config) - _CONFIG_KEYS)
    if unknown:
        raise RiskInvalid(f"unknown risk config keys: {unknown}")
    out: dict[str, Any] = {}
    for key in _PCT_KEYS:
        if config.get(key) is None:
            continue
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RiskInvalid(f"{key} must be a number")
        number = float(value)
        if not math.isfinite(number) or not 0 < number <= 1:
            raise RiskInvalid(f"{key} must be a fraction in (0, 1]")
        out[key] = number
    if config.get("max_holding_days") is not None:
        days = config["max_holding_days"]
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise RiskInvalid("max_holding_days must be an integer >= 1")
        out["max_holding_days"] = days
    if config.get("max_drawdown_halt_all") is not None:
        halt = config["max_drawdown_halt_all"]
        if not isinstance(halt, bool):
            raise RiskInvalid("max_drawdown_halt_all must be true or false")
        out["max_drawdown_halt_all"] = halt
    return out


async def load_risk_config(
    owner_id: str, *, as_of: date | datetime | None = None
) -> dict[str, Any] | None:
    """The owner's active risk limits asset, or ``None`` when none is set.

    ``active_policies`` returns newest effective first; the first valid non-empty
    ``structured`` object supplies the limits.
    """
    from src.server.services import private_assets

    effective: datetime | None = None
    if isinstance(as_of, datetime):
        effective = as_of if as_of.tzinfo else as_of.replace(tzinfo=UTC)
    elif as_of is not None:
        effective = min(
            datetime.combine(as_of, time.max, tzinfo=UTC), datetime.now(UTC)
        )
    assets = await private_assets.active_policies(
        owner_id, as_of=effective, scope=RISK_SCOPE
    )
    invalid = None
    for asset in assets:
        structured = asset.get("structured")
        if structured is None and isinstance(asset.get("version"), Mapping):
            structured = asset["version"].get("structured")
        if structured:
            try:
                config = validate_config(structured)
            except RiskInvalid as exc:
                logging.getLogger(__name__).warning(
                    "Skipping invalid risk:limits: %s", exc
                )
                invalid = exc
                continue
            await policy_evaluator.record_asset_use(
                owner_id, asset, "risk:limits", set()
            )
            return config
    if invalid:
        raise invalid
    return None


def _equity_points(series: Any, market: str, as_of) -> list[tuple[date, float]]:
    points: list[tuple[date, float]] = []
    if not isinstance(series, Sequence) or isinstance(series, (str, bytes)):
        return points
    for row in series:
        if not isinstance(row, Mapping):
            continue
        at = row.get("date") or row.get("at") or row.get("observed_at")
        if isinstance(as_of, datetime) and isinstance(at, datetime):
            if ledger._dt(at, market) > ledger._dt(as_of, market):
                continue
        when = _date(at, market)
        value = _number(row.get("equity"))
        if value is None:
            value = _number(row.get("total_assets"))
        if when is not None and value is not None:
            points.append((when, value))
    points.sort(key=lambda point: point[0])
    return points


def evaluate(
    *,
    config: Mapping[str, Any] | None,
    positions: Sequence[Mapping[str, Any]] = (),
    snapshots: Sequence[Mapping[str, Any]] = (),
    as_of: date | datetime | str,
    equity_series: Sequence[Mapping[str, Any]] | None = None,
    position_entries: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate the limits against current holdings; pure, no I/O."""
    market = next(
        (
            ledger.order_market(r)
            for r in (*positions, *snapshots)
            if isinstance(r, Mapping) and ledger.order_market(r)
        ),
        "",
    )
    as_of_date = _date(as_of, market)
    if as_of_date is None:
        raise RiskInvalid("as_of must be an ISO date or datetime")
    cfg = validate_config(config) if config is not None else {}
    if not cfg:
        return {
            "status": "unconfigured",
            "notes": ["risk: unconfigured"],
            "exits": [],
            "block_opens": [],
            "block_all": [],
        }

    prices: dict[str, float] = {}
    for row in snapshots:
        if isinstance(row, Mapping) and row.get("code") is not None:
            price = _positive(row.get("last_price"))
            if price is not None:
                prices[str(row["code"]).strip().upper()] = price
    entries: dict[str, Mapping[str, Any]] = {}
    if isinstance(position_entries, Mapping):
        for symbol, value in position_entries.items():
            key = str(symbol).strip().upper()
            entries[key] = value if isinstance(value, Mapping) else {"cost_price": value}

    notes: list[str] = []
    exits: list[dict[str, Any]] = []
    stop = cfg.get("stop_loss_pct")
    take = cfg.get("take_profit_pct")
    max_days = cfg.get("max_holding_days")
    for row in positions:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("code") or "").strip().upper()
        qty = _number(row.get("qty"))
        if not code or qty is None or qty <= 0:
            continue
        entry = entries.get(code, {})
        cost = _positive(row.get("cost_price"))
        if cost is None:
            cost = _positive(entry.get("cost_price"))
        venue = ledger.order_market(row, market)
        opened = _date(row.get("opened_at"), venue) or _date(
            row.get("entry_date"), venue
        )
        if opened is None:
            opened = _date(entry.get("opened_at"), venue) or _date(
                entry.get("entry_date"), venue
            )
        reasons: list[str] = []
        if stop is not None or take is not None:
            price = prices.get(code)
            if price is None:
                notes.append(f"risk: {code}: no snapshot last_price, stop_loss/take_profit skipped")
            elif cost is None:
                notes.append(f"risk: {code}: no cost_price, stop_loss/take_profit skipped")
            else:
                pnl = (price - cost) / cost
                if stop is not None and pnl <= -stop:
                    reasons.append(f"stop_loss: pnl {pnl * 100:.2f}% <= -{stop * 100:.2f}%")
                if take is not None and pnl >= take:
                    reasons.append(f"take_profit: pnl {pnl * 100:.2f}% >= {take * 100:.2f}%")
        if max_days is not None:
            if opened is None:
                notes.append(f"risk: {code}: no opened_at, max_holding_days skipped")
            else:
                held = (_date(as_of, venue) - opened).days
                if held >= max_days:
                    reasons.append(f"max_holding_days: held {held}d >= {max_days}d")
        if reasons:
            exits.append(
                {
                    "symbol": code,
                    "reason": "; ".join(reasons),
                    "reasons": reasons,
                    "price": prices.get(code),
                    "cost_price": cost,
                }
            )

    block_opens: list[str] = []
    block_all: list[str] = []
    halt_all = bool(cfg.get("max_drawdown_halt_all"))
    if halt_all and not (cfg.get("daily_drawdown_pct") or cfg.get("max_drawdown_pct")):
        notes.append(
            "risk: max_drawdown_halt_all has no threshold, set daily_drawdown_pct "
            "or max_drawdown_pct"
        )
    if cfg.get("daily_drawdown_pct") or cfg.get("max_drawdown_pct"):
        points = [
            point
            for point in _equity_points(equity_series, market, as_of)
            if point[0] <= as_of_date
        ]
        if not points:
            notes.append("risk: no equity data, daily_drawdown/max_drawdown skipped")
        else:
            current = points[-1][1]
            daily = cfg.get("daily_drawdown_pct")
            if daily is not None:
                day_points = [value for when, value in points if when == as_of_date]
                if not day_points or day_points[0] <= 0:
                    notes.append(
                        f"risk: no day-open equity for {as_of_date.isoformat()}, "
                        "daily_drawdown skipped"
                    )
                else:
                    drawdown = (day_points[0] - current) / day_points[0]
                    if drawdown >= daily:
                        reason = f"daily_drawdown: {drawdown * 100:.2f}% >= {daily * 100:.2f}%"
                        block_opens.append(reason)
                        if halt_all:
                            block_all.append(f"{reason} (halt_all)")
            max_dd = cfg.get("max_drawdown_pct")
            if max_dd is not None and any(value > 0 for _, value in points):
                peak = max(value for _, value in points)
                drawdown = (peak - current) / peak
                if drawdown >= max_dd:
                    reason = f"max_drawdown: {drawdown * 100:.2f}% >= {max_dd * 100:.2f}%"
                    block_opens.append(reason)
                    if halt_all:
                        block_all.append(f"{reason} (halt_all)")

    return {
        "status": "active",
        "notes": notes,
        "exits": exits,
        "block_opens": block_opens,
        "block_all": block_all,
    }

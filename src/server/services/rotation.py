"""Dynamic stock selection and rotation: config -> score -> rank -> action.

配置驱动 / config-driven:
- Every threshold, weight and market whitelist comes from the owner's active
  private assets (``active_policies(owner_id, scope={"rotation": "config"})``,
  structured) or from an explicit ``config`` argument (tests / callers). No
  threshold, weight or market is hardcoded here, and a missing config raises
  ``RotationConfigMissing`` instead of falling back to defaults.
- 数据源注入：``snapshots`` (code, last_price, turnover, optional market) and
  ``bars_by_code`` (code -> ascending daily OHLCV bars with ``time_key`` or
  ``date``, ``close`` and for ``volume_ratio`` ``volume``) are passed in; this
  module never touches the network or OpenD.

Market limits are maps keyed by market (single-market scalar inputs remain valid).
Snapshots require an observation time. Percentiles and ranks are market-local,
shared slots are filled in descending normalized score order. A missing observation
retains a held slot without creating an exit signal.
"""

from __future__ import annotations

import asyncio
import math
from bisect import bisect_left, bisect_right
from zoneinfo import ZoneInfo
from market_protocol.calendars import get_calendar
from market_protocol.symbology import market_home
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any

POLICY_SCOPE = {"rotation": "config"}
FACTOR_NAMES = ("momentum", "trend", "volatility", "volume_ratio")
_UNIVERSE_KEYS = frozenset({"markets", "min_price", "min_turnover"})
_FACTOR_KEYS = frozenset({"window", "weight"})
_SELECTION_KEYS = frozenset({"max_positions", "enter_rank", "exit_rank", "min_score"})
_CONFIG_KEYS = frozenset({"universe", "factors", "selection"})


class RotationError(Exception):
    """A refused rotation operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RotationInvalid(RotationError):
    def __init__(self, message: str):
        super().__init__("invalid", message)


class RotationConfigMissing(RotationInvalid):
    def __init__(self, message: str):
        super().__init__(message)
        self.code = "config_missing"


class RotationNotFound(RotationError):
    def __init__(self, message: str = "Rotation run not found"):
        super().__init__("not_found", message)


class RotationForbidden(RotationError):
    def __init__(self, message: str = "Rotation run belongs to another owner"):
        super().__init__("forbidden", message)


class _Skip(Exception):
    """A code that cannot be scored; the message is its skip reason."""


def _db():
    from src.server.database import rotation as db

    return db


def _uuid_or_not_found(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        raise RotationNotFound() from None


def _number(value: Any, field: str, *, low: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RotationInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise RotationInvalid(f"{field} must be finite")
    if low is not None and number < low:
        raise RotationInvalid(f"{field} must be >= {low}")
    return number


def _integer(value: Any, field: str, *, low: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RotationInvalid(f"{field} must be an integer")
    if value < low:
        raise RotationInvalid(f"{field} must be >= {low}")
    return value


def _mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RotationInvalid(f"{field} must be an object")
    return value


def _reject_unknown(
    values: Mapping[str, Any], known: frozenset[str], field: str
) -> None:
    unknown = sorted(set(values) - known)
    if unknown:
        raise RotationInvalid(f"unknown {field} keys: {unknown}")


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and normalize a rotation config; raises ``RotationInvalid``."""
    if not isinstance(config, Mapping) or not config:
        raise RotationInvalid("rotation config must be a non-empty object")
    _reject_unknown(config, _CONFIG_KEYS, "config")
    for section in ("universe", "factors", "selection"):
        if section not in config:
            raise RotationInvalid(f"rotation config missing '{section}'")

    universe = _mapping(config["universe"], "universe")
    _reject_unknown(universe, _UNIVERSE_KEYS, "universe")
    for key in ("markets", "min_price", "min_turnover"):
        if key not in universe:
            raise RotationInvalid(f"rotation config missing universe.{key}")
    raw_markets = universe["markets"]
    if not isinstance(raw_markets, (list, tuple)) or not raw_markets:
        raise RotationInvalid("universe.markets must be a non-empty list")
    markets = []
    for item in raw_markets:
        if not isinstance(item, str) or not item.strip():
            raise RotationInvalid("universe.markets must contain non-empty strings")
        markets.append(item.strip().upper())

    factors_raw = _mapping(config["factors"], "factors")
    if not factors_raw:
        raise RotationInvalid("rotation config needs at least one factor")
    factors: dict[str, dict[str, Any]] = {}
    for name, raw in factors_raw.items():
        if name not in FACTOR_NAMES:
            raise RotationInvalid(
                f"unknown factor {name!r}; expected one of {list(FACTOR_NAMES)}"
            )
        spec = _mapping(raw, f"factors.{name}")
        _reject_unknown(spec, _FACTOR_KEYS, f"factors.{name}")
        for key in ("window", "weight"):
            if key not in spec:
                raise RotationInvalid(f"rotation config missing factors.{name}.{key}")
        factors[name] = {
            "window": _integer(spec["window"], f"factors.{name}.window"),
            "weight": _number(spec["weight"], f"factors.{name}.weight", low=0.0),
        }
    if sum(f["weight"] for f in factors.values()) <= 0:
        raise RotationInvalid("factor weights must sum to > 0")

    selection = _mapping(config["selection"], "selection")
    _reject_unknown(selection, _SELECTION_KEYS, "selection")
    for key in ("max_positions", "enter_rank", "exit_rank", "min_score"):
        if key not in selection:
            raise RotationInvalid(f"rotation config missing selection.{key}")
    max_positions = _integer(selection["max_positions"], "selection.max_positions")
    enter_rank = _integer(selection["enter_rank"], "selection.enter_rank")
    exit_rank = _integer(selection["exit_rank"], "selection.exit_rank")
    if exit_rank < enter_rank:
        raise RotationInvalid("selection.exit_rank must be >= selection.enter_rank")

    def limits(key):
        value = universe[key]
        if isinstance(value, Mapping):
            by_market = {
                str(m).strip().upper(): _number(v, f"universe.{key}.{m}", low=0)
                for m, v in value.items()
            }
            missing = set(markets) - by_market.keys()
            if missing:
                raise RotationInvalid(
                    f"universe.{key} missing limits for {sorted(missing)}"
                )
            return by_market
        if len(set(markets)) > 1:
            raise RotationInvalid(
                f"universe.{key} requires per-market limits for {sorted(set(markets))}"
            )
        return _number(value, f"universe.{key}", low=0)

    return {
        "universe": {
            "markets": sorted(set(markets)),
            "min_price": limits("min_price"),
            "min_turnover": limits("min_turnover"),
        },
        "factors": {name: factors[name] for name in FACTOR_NAMES if name in factors},
        "selection": {
            "max_positions": max_positions,
            "enter_rank": enter_rank,
            "exit_rank": exit_rank,
            "min_score": _number(selection["min_score"], "selection.min_score"),
        },
    }


async def load_rotation_config(
    owner_id: str, *, as_of: date | datetime | None = None
) -> dict[str, Any]:
    """The owner's active rotation config from private assets.

    ``active_policies`` returns newest effective first; the first asset with a
    non-empty ``structured`` object is the configuration, and it must validate
    in full (no partial merge, no defaults).
    """
    from src.server.services import policy_evaluator, private_assets

    effective = decision_time(as_of) if as_of is not None else None
    assets = await private_assets.active_policies(
        owner_id, as_of=effective, scope=POLICY_SCOPE
    )
    for asset in assets:
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if isinstance(structured, dict) and structured:
            config = validate_config(structured)
            await policy_evaluator.record_asset_use(
                owner_id, asset, "rotation:config", set()
            )
            return config
    raise RotationConfigMissing(
        "no active rotation config: approve a private asset with scope "
        f"{POLICY_SCOPE} whose structured object holds universe/factors/selection"
    )


def _parse_date(value: Any, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            pass
    raise RotationInvalid(f"{field} must be an ISO date or datetime")


def decision_time(value: date | str | datetime) -> datetime:
    """A date-only replay starts at 00:00 UTC. A live local date means now."""
    if isinstance(value, str):
        try:
            value = (
                date.fromisoformat(value)
                if len(value) == 10
                else datetime.fromisoformat(value)
            )
        except ValueError:
            raise RotationInvalid("invalid as_of") from None
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise RotationInvalid("as_of requires a timezone")
        return value.astimezone(UTC)
    if not isinstance(value, date):
        raise RotationInvalid("invalid as_of")
    return (
        datetime.now(UTC)
        if value == date.today()
        else datetime.combine(value, time.min, UTC)
    )


def latest_closed(market: str, at: datetime):
    home = market_home(market.lower())
    if not home:
        raise ValueError(f"no calendar for market {market}")
    calendar = get_calendar(home[0])
    day = at.astimezone(ZoneInfo(home[1])).date()
    close = calendar.session_close_ms(day)
    if close is None or close > at.timestamp() * 1000:
        day = calendar.previous_session(day)
    return calendar, day


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _code_market(code: str, snapshot: Mapping[str, Any]) -> str:
    raw = snapshot.get("market")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    prefix, _, suffix = code.upper().partition(".")
    return prefix if prefix in ("HK", "US") else suffix.rsplit(".", 1)[-1]


def select_closed_bars(
    bars: Any,
    as_of: date | str | datetime,
    *,
    closed_bars_only: bool = True,
    market: str | None = None,
) -> list[Mapping[str, Any]]:
    """Only completed sessions. Legacy unqualified lists have date precision only."""
    at = decision_time(as_of)
    calendar, last = latest_closed(market, at) if market else (None, at.date())
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)):
        raise ValueError("bars must be a list")
    local_day = (
        at.astimezone(ZoneInfo(market_home(market.lower())[1])).date().isoformat()
        if market
        else None
    )
    selected: list[Mapping[str, Any]] = []
    for bar in bars:
        if not isinstance(bar, Mapping):
            raise ValueError("bar is not an object")
        raw_date = bar.get("time_key", bar.get("date"))
        if raw_date is None:
            raise ValueError("bar has no time_key/date")
        try:
            bar_date = _parse_date(raw_date, "time_key")
        except RotationInvalid:
            raise ValueError(f"bad bar date {raw_date!r}") from None
        if bar_date > last or (calendar and not calendar.is_trading_day(bar_date)):
            continue
        if bar.get("available_at") and decision_time(bar["available_at"]) > at:
            continue
        version = str(bar.get("adjustment_version") or "")
        if (
            local_day
            and len(version) == 10
            and version[4] == "-"
            and version > local_day
        ):
            continue
        closed = bar.get("closed")
        if isinstance(closed, bool):
            if not closed:
                continue
        elif not calendar and closed_bars_only and bar_date == last:
            continue
        selected.append(bar)
    return selected


def _closed_bars(
    bars: Any,
    as_of: datetime,
    *,
    market: str,
    need_volume: bool,
    periods: int,
    closed_bars_only: bool = True,
) -> list[tuple[date, float, float]]:
    """Closed bars as (date, close, volume); strictly ascending."""
    try:
        selected = select_closed_bars(
            bars, as_of, market=market, closed_bars_only=closed_bars_only
        )
    except ValueError as exc:
        raise _Skip(str(exc)) from None
    closed: list[tuple[date, float, float]] = []
    for bar in selected[-periods:]:
        bar_date = _parse_date(bar.get("time_key", bar.get("date")), "time_key")
        close = _as_float(bar.get("close"))
        if close is None or close <= 0:
            raise _Skip(f"bad close on {bar_date}")
        if bar.get("suspension") or bar.get("suspended") or bar.get("volume") == 0:
            raise _Skip(f"suspended or zero volume on {bar_date}")
        volume = _as_float(bar.get("volume")) if need_volume else 0.0
        if need_volume and (volume is None or volume < 0):
            raise _Skip(f"bad volume on {bar_date}")
        if closed and bar_date <= closed[-1][0]:
            raise _Skip("bars are not strictly ascending by date")
        closed.append((bar_date, close, volume or 0.0))
    return closed


def _raw_factor(
    name: str, window: int, closes: list[float], volumes: list[float]
) -> float:
    if name == "momentum":
        if len(closes) < window + 1:
            raise _Skip(
                f"momentum({window}) needs {window + 1} closed bars, got {len(closes)}"
            )
        return closes[-1] / closes[-1 - window] - 1.0
    if name == "trend":
        if len(closes) < window:
            raise _Skip(
                f"trend({window}) needs {window} closed bars, got {len(closes)}"
            )
        sma = sum(closes[-window:]) / window
        return closes[-1] / sma - 1.0
    if name == "volatility":
        if len(closes) < window + 1:
            raise _Skip(
                f"volatility({window}) needs {window + 1} closed bars, got {len(closes)}"
            )
        tail = closes[-(window + 1) :]
        rets = [math.log(b / a) for a, b in zip(tail, tail[1:])]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return -math.sqrt(var)
    # volume_ratio
    if len(volumes) < window + 1:
        raise _Skip(
            f"volume_ratio({window}) needs {window + 1} closed bars, got {len(volumes)}"
        )
    prior = volumes[-(window + 1) : -1]
    average = sum(prior) / window
    if average <= 0:
        raise _Skip("volume_ratio: prior average volume is <= 0")
    return volumes[-1] / average


def score_universe(
    config: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
    bars_by_code: Mapping[str, Any],
    as_of: date | str | datetime,
    *,
    extra_codes: Iterable[str] = (),
    closed_bars_only: bool = True,
) -> dict[str, Any]:
    """Filter, compute factors on closed bars, percentile-score and rank.

    Returns ``{"ranked": [...], "skipped": [...], "universe_count": int}``.
    Pure: no I/O, no clock, no global state.
    """
    cfg = validate_config(config)
    at = decision_time(as_of)
    universe = cfg["universe"]
    factors_cfg = cfg["factors"]
    need_volume = "volume_ratio" in factors_cfg
    periods = max(
        spec["window"] + (name != "trend") for name, spec in factors_cfg.items()
    )
    markets = set(universe["markets"])

    seen: set[str] = set()
    skipped: list[dict[str, Any]] = []
    raws = []
    populations = {}
    observations = {}

    def skip(code: str, reason: str, *, eliminated=False) -> None:
        skipped.append({"code": code, "reason": reason, "eliminated": eliminated})

    for item in snapshots:
        if not isinstance(item, Mapping):
            raise RotationInvalid("snapshots must be a list of objects")
        raw_code = item.get("code")
        code = str(raw_code).strip() if raw_code is not None else ""
        if not code:
            raise RotationInvalid("each snapshot needs a non-empty code")
        if code in seen:
            continue
        seen.add(code)
        market = _code_market(code, item)
        if market not in markets:
            skip(code, f"market {market or '(none)'} not in {sorted(markets)}")
            continue
        currency = {"HK": "HKD", "US": "USD"}.get(market)
        if not currency or (item.get("currency") and item["currency"] != currency):
            skip(code, "unknown or inconsistent currency")
            continue
        if item.get("suspension") or item.get("suspended") or item.get("is_suspended"):
            skip(code, "suspended")
            continue
        price, turnover = (
            _as_float(item.get("last_price")),
            _as_float(item.get("turnover")),
        )
        if price is None or price <= 0:
            skip(code, "missing or invalid last_price")
            continue
        if turnover is None or turnover <= 0:
            skip(code, "missing or invalid turnover")
            continue
        stamp = item.get("as_of") or item.get("source_time")
        try:
            observed = decision_time(stamp) if stamp else None
        except RotationInvalid:
            observed = None
        calendar, last = latest_closed(market, at)
        current_day = at.astimezone(ZoneInfo(market_home(market.lower())[1])).date()
        session_open = calendar.session_open_ms(current_day)
        earliest = (
            session_open
            if session_open and session_open <= at.timestamp() * 1000
            else calendar.session_open_ms(last)
        )
        if observed is None or observed > at or observed.timestamp() * 1000 < earliest:
            skip(code, "missing, stale or future snapshot at decision time")
            continue
        observations[code] = {
            "market": market,
            "currency": currency,
            "snapshot_time": observed.isoformat(),
            "last_session": last.isoformat(),
            "lot_size": item.get("lot_size"),
            "multiplier": item.get("multiplier"),
        }
        limits = {}
        for key in ("min_price", "min_turnover"):
            raw = universe[key]
            limits[key] = raw[market] if isinstance(raw, Mapping) else raw
        try:
            bars = _closed_bars(
                bars_by_code.get(code),
                at,
                market=market,
                need_volume=need_volume,
                periods=periods,
                closed_bars_only=closed_bars_only,
            )
            if not bars:
                raise _Skip(f"no closed bars before {at}")
            closes = [b[1] for b in bars]
            volumes = [b[2] for b in bars]
            values = {
                name: _raw_factor(name, spec["window"], closes, volumes)
                for name, spec in factors_cfg.items()
            }
            expected = last
            for day, _, _ in reversed(bars):
                if day != expected:
                    raise _Skip(
                        f"stale, halted or missing session {expected}; last bar {bars[-1][0]}"
                    )
                expected = calendar.previous_session(day)
        except _Skip as exc:
            skip(code, str(exc))
            continue
        if price < limits["min_price"] or turnover < limits["min_turnover"]:
            key = "min_price" if price < limits["min_price"] else "min_turnover"
            skip(code, f"below {key} {limits[key]} {currency}", eliminated=True)
            continue
        raws.append((market, code, values))
        populations.setdefault(market, []).append(code)

    for code in extra_codes:
        symbol = str(code).strip()
        if symbol and symbol not in seen:
            seen.add(symbol)
            skip(symbol, "no snapshot")

    total_weight = sum(spec["weight"] for spec in factors_cfg.values())
    columns = {
        (m, name): sorted(values[name] for market, _, values in raws if market == m)
        for m in populations
        for name in factors_cfg
    }
    scored = []
    for market, code, values in raws:
        factors: dict[str, Any] = {}
        score = 0.0
        for name, spec in factors_cfg.items():
            col = columns[market, name]
            pct = (bisect_left(col, values[name]) + bisect_right(col, values[name])) / (
                2 * len(col)
            )
            contribution = spec["weight"] * pct / total_weight
            score += contribution
            factors[name] = {
                "raw": values[name],
                "percentile": pct,
                "weight": spec["weight"],
                "contribution": contribution,
            }
        scored.append(
            {
                "code": code,
                "score": score,
                "factors": factors,
                "market": market,
                "currency": observations[code]["currency"],
            }
        )
    scored.sort(key=lambda row: (-row["score"], row["code"]))
    ranks = dict.fromkeys(populations, 0)
    for row in scored:
        ranks[row["market"]] += 1
        row["rank"] = ranks[row["market"]]
    skipped.sort(key=lambda row: row["code"])
    return {
        "ranked": scored,
        "skipped": skipped,
        "universe_count": len(seen),
        "populations": populations,
        "observations": observations,
    }


def _normalize_symbols(symbols: Any, field: str) -> list[str]:
    if isinstance(symbols, str) or not isinstance(symbols, (list, tuple)):
        raise RotationInvalid(f"{field} must be a list of codes")
    out: list[str] = []
    for item in symbols:
        if not isinstance(item, str) or not item.strip():
            raise RotationInvalid(f"{field} must contain non-empty strings")
        out.append(item.strip())
    return list(dict.fromkeys(out))


def decide_actions(
    ranked: Sequence[Mapping[str, Any]],
    skipped: Sequence[Mapping[str, Any]],
    current_symbols: Sequence[str],
    selection: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Turn ranks into enter/hold/exit/watch with hysteresis and position cap."""
    held = set(current_symbols)
    max_positions = int(selection["max_positions"])
    enter_rank = int(selection["enter_rank"])
    exit_rank = int(selection["exit_rank"])
    min_score = float(selection["min_score"])

    actions: dict[str, tuple[str, str]] = {}
    hold_entries = [
        row for row in ranked if row["code"] in held and row["rank"] <= exit_rank
    ]
    kept = hold_entries[:max_positions]
    for row in kept:
        actions[row["code"]] = (
            "hold",
            f"held; rank {row['rank']} <= exit_rank {exit_rank}",
        )
    for row in hold_entries[max_positions:]:
        actions[row["code"]] = (
            "exit",
            f"held; rank {row['rank']} beyond max_positions {max_positions}",
        )
    for row in ranked:
        code = row["code"]
        if code in actions or code not in held:
            continue
        actions[code] = ("exit", f"held; rank {row['rank']} > exit_rank {exit_rank}")

    unknown = (
        held
        - {row["code"] for row in ranked}
        - {row["code"] for row in skipped if row.get("eliminated")}
    )
    slots = max(0, max_positions - len(kept) - len(unknown))
    for row in ranked:
        code = row["code"]
        if code in actions or code in held:
            continue
        if row["rank"] <= enter_rank and row["score"] >= min_score and slots > 0:
            slots -= 1
            actions[code] = (
                "enter",
                f"rank {row['rank']} <= enter_rank {enter_rank} and "
                f"score {row['score']:.4f} >= min_score {min_score}",
            )
        elif row["rank"] > enter_rank:
            reason = f"not held; rank {row['rank']} > enter_rank {enter_rank}"
            actions[code] = ("watch", reason)
        elif row["score"] < min_score:
            reason = f"not held; score {row['score']:.4f} < min_score {min_score}"
            actions[code] = ("watch", reason)
        else:
            actions[code] = (
                "watch",
                f"not held; no free slot (max_positions {max_positions})",
            )

    for row in skipped:
        code = row["code"]
        if code in unknown:
            actions[code] = ("hold", f"held; data gap: {row['reason']}")
        elif code in held:
            actions[code] = (
                "exit",
                f"held; dropped out of ranking: {row['reason']}",
            )
        else:
            actions[code] = ("watch", f"skip: {row['reason']}")

    items: list[dict[str, Any]] = []
    for row in ranked:
        action, reason = actions[row["code"]]
        items.append(
            {
                "code": row["code"],
                "rank": row["rank"],
                "score": row["score"],
                "factors": row["factors"],
                "action": action,
                "reason": reason,
            }
        )
    for row in skipped:
        action, reason = actions[row["code"]]
        items.append(
            {
                "code": row["code"],
                "rank": None,
                "score": None,
                "factors": {},
                "action": action,
                "reason": reason,
            }
        )
    return items


async def run_rotation(
    owner_id: str,
    current_symbols: Sequence[str],
    snapshots: Sequence[Mapping[str, Any]],
    bars_by_code: Mapping[str, Any],
    as_of: date | str | datetime,
    config: Mapping[str, Any] | None = None,
    *,
    trigger: str = "api",
    closed_bars_only: bool = True,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Score the universe, decide rotation actions and persist one run.

    ``config`` is explicit for tests/callers; when omitted it is loaded from
    the owner's active private asset (``RotationConfigMissing`` if absent).
    Returns the stored run with its items.
    """
    db = db_module or _db()
    at = decision_time(as_of)
    if at > datetime.now(UTC):
        raise RotationInvalid("future as_of decisions are not available")
    current = _normalize_symbols(current_symbols, "current_symbols")
    if not isinstance(snapshots, (list, tuple)):
        raise RotationInvalid("snapshots must be a list of objects")
    if not isinstance(bars_by_code, Mapping):
        raise RotationInvalid("bars_by_code must be an object of code -> bars")
    cfg = (
        validate_config(config)
        if config is not None
        else await load_rotation_config(owner_id, as_of=at)
    )
    try:
        scored = await asyncio.to_thread(
            score_universe,
            cfg,
            snapshots,
            bars_by_code,
            at,
            extra_codes=current,
            closed_bars_only=closed_bars_only,
        )
        cfg["decision_time"] = at.isoformat()
        cfg["ranking_populations"] = scored["populations"]
        cfg["observations"] = scored["observations"]
        items = decide_actions(
            scored["ranked"], scored["skipped"], current, cfg["selection"]
        )
    except Exception as exc:  # stored so a failed attempt stays visible
        await db.create_run(
            owner_id,
            trigger=trigger,
            config=cfg,
            universe_count=len(
                {s.get("code") for s in snapshots if isinstance(s, Mapping)}
                | set(current)
            ),
            ranked_count=0,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            items=[],
        )
        raise
    return await db.create_run(
        owner_id,
        trigger=trigger,
        config=cfg,
        universe_count=scored["universe_count"],
        ranked_count=len(scored["ranked"]),
        status="done",
        error=None,
        items=items,
    )


async def _require_run(db: Any, owner_id: str, run_id: Any) -> dict[str, Any]:
    rid = _uuid_or_not_found(run_id)
    row = await db.get_run(owner_id, rid)
    if row is not None:
        return row
    owner = await db.run_owner(rid)
    if owner is not None and owner != owner_id:
        raise RotationForbidden()
    raise RotationNotFound()


async def list_runs(
    owner_id: str, *, limit: int = 100, db_module: Any | None = None
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_runs(owner_id, limit=max(1, min(limit, 500)))


async def get_run(
    owner_id: str, run_id: Any, *, db_module: Any | None = None
) -> dict[str, Any]:
    return await _require_run(db_module or _db(), owner_id, run_id)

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

Config shape (all keys required, unknown keys rejected) / 配置形状:
```json
{
  "universe": {
    "markets": ["HK", "US"],     // code suffix after the last "." (or snapshot.market)
    "min_price": 1.0,            // snapshot.last_price >= min_price
    "min_turnover": 1000000      // snapshot.turnover >= min_turnover
  },
  "factors": {                   // at least one; each has window and weight
    "momentum":     {"window": 20, "weight": 0.4},  // close/close[-1-w] - 1
    "trend":        {"window": 20, "weight": 0.3},  // close/SMA(w) - 1
    "volatility":   {"window": 20, "weight": 0.2},  // -stdev(log returns, w)
    "volume_ratio": {"window": 20, "weight": 0.1}   // last volume / mean(prior w)
  },
  "selection": {
    "max_positions": 5,
    "enter_rank": 5,             // must be <= exit_rank (hysteresis)
    "exit_rank": 10,
    "min_score": 0.5             // score is a weighted average of factor
  }                              // percentiles in [0, 1]
}
```

Algorithm / 算法:
1. Filter snapshots by market whitelist, min_price and min_turnover; codes
   missing or failing any filter are ``skip``-ped with a reason.
2. Use only bars that had closed by ``as_of`` (``select_closed_bars``): by
   default bars dated strictly before ``as_of`` day (the as_of daily bar is
   excluded; a bar with an explicit boolean ``closed`` flag overrides it, and
   ``closed_bars_only=False`` restores ``<= as_of``). Future bars are always
   ignored. A code lacking enough closed bars for a configured factor is
   skipped with a reason (``insufficient bars for ...``).
3. Each factor's raw value is turned into a cross-sectional percentile
   ``(count_less + 0.5 * count_equal) / n``; score is the weighted average of
   percentiles (weights normalised to sum 1). Rank 1 = highest score, ties
   broken by code ascending.
4. Actions: held and rank <= exit_rank -> ``hold`` (at most ``max_positions``
   holds, the lowest-ranked over the cap exit); held and rank > exit_rank, or
   held and dropped out of scoring -> ``exit``; not held, rank <= enter_rank,
   score >= min_score and a free slot (``max_positions - holds``) -> ``enter``
   in rank order; everything else -> ``watch``.
"""

from __future__ import annotations

import math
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

    return {
        "universe": {
            "markets": sorted(set(markets)),
            "min_price": _number(universe["min_price"], "universe.min_price", low=0.0),
            "min_turnover": _number(
                universe["min_turnover"], "universe.min_turnover", low=0.0
            ),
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
    owner_id: str, *, as_of: date | None = None
) -> dict[str, Any]:
    """The owner's active rotation config from private assets.

    ``active_policies`` returns newest effective first; the first asset with a
    non-empty ``structured`` object is the configuration, and it must validate
    in full (no partial merge, no defaults).
    """
    from src.server.services import private_assets

    effective = None
    if as_of is not None:
        effective = datetime.combine(as_of, time(23, 59, 59), tzinfo=UTC)
    assets = await private_assets.active_policies(
        owner_id, as_of=effective, scope=POLICY_SCOPE
    )
    for asset in assets:
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if isinstance(structured, dict) and structured:
            return validate_config(structured)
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


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _code_market(code: str, snapshot: Mapping[str, Any]) -> str:
    raw = snapshot.get("market")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    return code.rsplit(".", 1)[-1].upper() if "." in code else ""


def select_closed_bars(
    bars: Any,
    as_of: date | str | datetime,
    *,
    closed_bars_only: bool = True,
) -> list[Mapping[str, Any]]:
    """The bars that had closed by ``as_of``; future bars are always dropped.

    保守规则（默认 ``closed_bars_only=True``）：只取日期严格早于 ``as_of`` 当日的
    bar，当日日线在 as_of 时尚未收盘（美股夜盘 / 港股收盘时点不同），不参与评分。
    bar 带显式布尔 ``closed`` 标记时以标记为准（``True`` 当日可用，``False`` 永不可用）；
    ``closed_bars_only=False`` 对未标记 bar 恢复 ``bar_date <= as_of``。
    Raises ``ValueError`` for malformed input.
    """
    as_of_date = _parse_date(as_of, "as_of")
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)):
        raise ValueError("bars must be a list")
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
        if bar_date > as_of_date:
            continue
        closed = bar.get("closed")
        if isinstance(closed, bool):
            if not closed:
                continue
        elif closed_bars_only and bar_date == as_of_date:
            continue
        selected.append(bar)
    return selected


def _closed_bars(
    bars: Any,
    as_of: date,
    *,
    need_volume: bool,
    closed_bars_only: bool = True,
) -> list[tuple[date, float, float]]:
    """Closed bars as (date, close, volume); strictly ascending."""
    try:
        selected = select_closed_bars(bars, as_of, closed_bars_only=closed_bars_only)
    except ValueError as exc:
        raise _Skip(str(exc)) from None
    closed: list[tuple[date, float, float]] = []
    for bar in selected:
        bar_date = _parse_date(bar.get("time_key", bar.get("date")), "time_key")
        close = _as_float(bar.get("close"))
        if close is None or close <= 0:
            raise _Skip(f"bad close on {bar_date}")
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


def _percentile(value: float, values: list[float]) -> float:
    less = sum(1 for v in values if v < value)
    equal = sum(1 for v in values if v == value)
    return (less + 0.5 * equal) / len(values)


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
    as_of_date = _parse_date(as_of, "as_of")
    universe = cfg["universe"]
    factors_cfg = cfg["factors"]
    need_volume = "volume_ratio" in factors_cfg
    markets = set(universe["markets"])

    seen: set[str] = set()
    skipped: list[dict[str, Any]] = []
    raws: list[tuple[str, dict[str, float]]] = []

    def skip(code: str, reason: str) -> None:
        skipped.append({"code": code, "reason": reason})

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
        price = _as_float(item.get("last_price"))
        if price is None:
            skip(code, "missing last_price")
            continue
        if price < universe["min_price"]:
            skip(code, f"last_price {price} < min_price {universe['min_price']}")
            continue
        turnover = _as_float(item.get("turnover"))
        if turnover is None:
            skip(code, "missing turnover")
            continue
        if turnover < universe["min_turnover"]:
            skip(code, f"turnover {turnover} < min_turnover {universe['min_turnover']}")
            continue
        try:
            bars = _closed_bars(
                bars_by_code.get(code),
                as_of_date,
                need_volume=need_volume,
                closed_bars_only=closed_bars_only,
            )
            if not bars:
                raise _Skip(f"no closed bars before {as_of_date}")
            closes = [b[1] for b in bars]
            volumes = [b[2] for b in bars]
            values = {
                name: _raw_factor(name, spec["window"], closes, volumes)
                for name, spec in factors_cfg.items()
            }
        except _Skip as exc:
            skip(code, str(exc))
            continue
        raws.append((code, values))

    for code in extra_codes:
        symbol = str(code).strip()
        if symbol and symbol not in seen:
            seen.add(symbol)
            skip(symbol, "no snapshot")

    total_weight = sum(spec["weight"] for spec in factors_cfg.values())
    columns: dict[str, list[float]] = {
        name: [values[name] for _, values in raws] for name in factors_cfg
    }
    scored: list[dict[str, Any]] = []
    for code, values in raws:
        factors: dict[str, Any] = {}
        score = 0.0
        for name, spec in factors_cfg.items():
            pct = _percentile(values[name], columns[name])
            contribution = spec["weight"] * pct / total_weight
            score += contribution
            factors[name] = {
                "raw": values[name],
                "percentile": pct,
                "weight": spec["weight"],
                "contribution": contribution,
            }
        scored.append({"code": code, "score": score, "factors": factors})
    scored.sort(key=lambda row: (-row["score"], row["code"]))
    for index, row in enumerate(scored, start=1):
        row["rank"] = index
    skipped.sort(key=lambda row: row["code"])
    return {"ranked": scored, "skipped": skipped, "universe_count": len(seen)}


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

    slots = max(0, max_positions - len(kept))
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
        if code in held:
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
    as_of_date = _parse_date(as_of, "as_of")
    current = _normalize_symbols(current_symbols, "current_symbols")
    if not isinstance(snapshots, (list, tuple)):
        raise RotationInvalid("snapshots must be a list of objects")
    if not isinstance(bars_by_code, Mapping):
        raise RotationInvalid("bars_by_code must be an object of code -> bars")
    cfg = (
        validate_config(config)
        if config is not None
        else await load_rotation_config(owner_id, as_of=as_of_date)
    )
    try:
        scored = score_universe(
            cfg,
            snapshots,
            bars_by_code,
            as_of_date,
            extra_codes=current,
            closed_bars_only=closed_bars_only,
        )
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

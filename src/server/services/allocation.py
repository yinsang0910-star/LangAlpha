"""Capital allocation planning driven by the owner's private assets.

No threshold is hardcoded: ``plan_allocation`` reads the owner's active private
asset with scope ``{"allocation": "config"}`` (through
``private_assets.active_policies``) unless an explicit ``config`` is supplied.
A missing or invalid config raises a clear error instead of falling back to a
default plan.

Config shape / 配置形状 (all keys required unless noted; unknown keys rejected):

```json
{
  "reserve_pct": 0.20,             // 0 <= x < 1: share of total_capital held as cash
  "per_position_max_pct": 0.10,    // 0 < x <= 1: max single-position size / total_capital
  "strategies": [
    {
      "name": "trend",             // unique non-empty name
      "weight": 3,                 // >= 0; > 0 when enabled
      "max_weight": 0.50,          // enabled: 0 < x <= 1 cap; disabled: ignored (>= 0)
      "enabled": true,             // disabled strategies get 0 allocation
      "max_positions": 5           // optional int >= 1; caps per-position size
    }
  ]
}
```

Rules / 规则:
- Enabled weights are normalised to sum to 1 over the deployable amount
  ``total_capital * (1 - reserve_pct)``. ``max_weight`` caps each normalized
  weight; excess is redistributed proportionally among uncapped strategies.
  The caps must be able to hold 100% (their sum must be >= 1); otherwise the
  config is invalid.
- A strategy's ``allocated_amount = deployable_amount * normalized_weight``.
  Per-position caps cannot exceed the strategy allocation, its configured split
  or its share of free cash. Each call covers one account and currency. Cash
  includes frozen funds, pending orders are part of frozen funds. Without cash
  facts, available amounts stay unknown and the result is a plan only.
- Disabled strategies remain in the output with zero weight/allocation/cap and
  do not take part in normalization; their ``max_weight`` is only checked to be
  a finite number >= 0 (it has no ``(0, 1]`` bound when disabled).
- ``allocated_total + reserve_amount`` never exceeds ``total_capital``; the
  check is done in ``Decimal`` and exposed as ``within_total_capital``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any

POLICY_SCOPE = {"allocation": "config"}
_CONFIG_KEYS = frozenset({"reserve_pct", "per_position_max_pct", "strategies"})
_STRATEGY_KEYS = frozenset({"name", "weight", "max_weight", "enabled", "max_positions"})
_REQUIRED_STRATEGY_KEYS = ("name", "weight", "max_weight", "enabled")
_ONE = Decimal("1")


class AllocationError(Exception):
    """A refused allocation operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class AllocationInvalid(AllocationError):
    def __init__(self, message: str):
        super().__init__("invalid", message)


class AllocationConfigMissing(AllocationInvalid):
    def __init__(self, message: str):
        super().__init__(message)
        self.code = "config_missing"


def _number(
    value: Any,
    field: str,
    *,
    minimum: Decimal | None = None,
    maximum: Decimal | None = None,
    minimum_exclusive: bool = False,
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AllocationInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise AllocationInvalid(f"{field} must be finite")
    dec = Decimal(str(value))
    if minimum is not None:
        if minimum_exclusive and dec <= minimum:
            raise AllocationInvalid(f"{field} must be > {minimum}")
        if not minimum_exclusive and dec < minimum:
            raise AllocationInvalid(f"{field} must be >= {minimum}")
    if maximum is not None and dec > maximum:
        raise AllocationInvalid(f"{field} must be <= {maximum}")
    return dec


def _reject_unknown(
    values: Mapping[str, Any], known: frozenset[str], field: str
) -> None:
    unknown = sorted(set(values) - known)
    if unknown:
        raise AllocationInvalid(f"unknown {field} keys: {unknown}")


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and normalize an allocation config (returns float values)."""
    if not isinstance(config, Mapping) or not config:
        raise AllocationInvalid("allocation config must be a non-empty object")
    _reject_unknown(config, _CONFIG_KEYS, "config")
    for key in ("reserve_pct", "per_position_max_pct", "strategies"):
        if key not in config:
            raise AllocationInvalid(f"allocation config missing '{key}'")
    reserve_pct = _number(
        config["reserve_pct"],
        "reserve_pct",
        minimum=Decimal("0"),
        maximum=_ONE,
        minimum_exclusive=False,
    )
    if reserve_pct >= _ONE:
        raise AllocationInvalid("reserve_pct must be < 1")
    per_position_max_pct = _number(
        config["per_position_max_pct"],
        "per_position_max_pct",
        minimum=Decimal("0"),
        maximum=_ONE,
        minimum_exclusive=True,
    )
    raw_strategies = config["strategies"]
    if not isinstance(raw_strategies, (list, tuple)) or not raw_strategies:
        raise AllocationInvalid("strategies must be a non-empty list")
    strategies: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, raw in enumerate(raw_strategies):
        field = f"strategies[{index}]"
        if not isinstance(raw, Mapping):
            raise AllocationInvalid(f"{field} must be an object")
        _reject_unknown(raw, _STRATEGY_KEYS, field)
        for key in _REQUIRED_STRATEGY_KEYS:
            if key not in raw:
                raise AllocationInvalid(f"{field} missing '{key}'")
        name = raw["name"]
        if not isinstance(name, str) or not name.strip():
            raise AllocationInvalid(f"{field}.name must be a non-empty string")
        name = name.strip()
        if name in names:
            raise AllocationInvalid(f"duplicate strategy name: {name!r}")
        names.add(name)
        enabled = raw["enabled"]
        if not isinstance(enabled, bool):
            raise AllocationInvalid(f"{field}.enabled must be true or false")
        weight = _number(raw["weight"], f"{field}.weight", minimum=Decimal("0"))
        if enabled:
            if weight <= 0:
                raise AllocationInvalid(
                    f"{field}.weight must be > 0 for an enabled strategy"
                )
            max_weight = _number(
                raw["max_weight"],
                f"{field}.max_weight",
                minimum=Decimal("0"),
                maximum=_ONE,
                minimum_exclusive=True,
            )
        else:
            max_weight = _number(
                raw["max_weight"], f"{field}.max_weight", minimum=Decimal("0")
            )
        max_positions = raw.get("max_positions")
        if max_positions is not None:
            if isinstance(max_positions, bool) or not isinstance(max_positions, int):
                raise AllocationInvalid(f"{field}.max_positions must be an integer")
            if max_positions < 1:
                raise AllocationInvalid(f"{field}.max_positions must be >= 1")
        strategies.append(
            {
                "name": name,
                "weight": float(weight),
                "max_weight": float(max_weight),
                "enabled": enabled,
                "max_positions": max_positions,
            }
        )
    enabled = [s for s in strategies if s["enabled"]]
    if not enabled:
        raise AllocationInvalid("at least one strategy must be enabled")
    cap_sum = sum(Decimal(str(s["max_weight"])) for s in enabled)
    if cap_sum < _ONE:
        raise AllocationInvalid(
            f"enabled max_weight caps sum to {float(cap_sum)} < 1; "
            "weights cannot be normalised within caps"
        )
    return {
        "reserve_pct": float(reserve_pct),
        "per_position_max_pct": float(per_position_max_pct),
        "strategies": strategies,
    }


def _normalized_weights(enabled: list[dict[str, Any]]) -> dict[str, Decimal]:
    """Water-fill normalized weights capped by each strategy's ``max_weight``."""
    remaining = _ONE
    open_names = [s["name"] for s in enabled]
    weights = {s["name"]: Decimal(str(s["weight"])) for s in enabled}
    caps = {s["name"]: Decimal(str(s["max_weight"])) for s in enabled}
    normalized = {s["name"]: Decimal("0") for s in enabled}
    while open_names:
        raw_total = sum(weights[name] for name in open_names)
        if raw_total <= 0:
            raise AllocationInvalid("enabled strategy weights must sum to > 0")
        proposed = {name: remaining * weights[name] / raw_total for name in open_names}
        capped = [name for name in open_names if proposed[name] > caps[name]]
        if not capped:
            normalized.update(proposed)
            remaining = Decimal("0")
            break
        for name in capped:
            normalized[name] = caps[name]
            remaining -= caps[name]
        open_names = [name for name in open_names if name not in capped]
        if remaining < 0:
            raise AllocationInvalid(
                "enabled max_weight caps cannot absorb 100% of the allocation"
            )
    if abs(remaining) > Decimal("1e-12"):
        raise AllocationInvalid(
            "enabled max_weight caps cannot absorb 100% of the allocation"
        )
    return normalized


def _validate_owner(owner_id: Any) -> str:
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise AllocationInvalid("owner_id is required")
    return owner_id


def compute_plan(
    owner_id: str,
    total_capital: Any,
    config: Mapping[str, Any],
    *,
    account_id: str | None = None,
    currency: str | None = None,
    cash: float | None = None,
    frozen: float = 0,
    invested: Mapping[str, float] | None = None,
    pending: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Pure allocation plan for an already-supplied config."""
    owner = _validate_owner(owner_id)
    total = _number(
        total_capital, "total_capital", minimum=Decimal("0"), minimum_exclusive=True
    )
    cfg = validate_config(config)
    reserve_pct = Decimal(str(cfg["reserve_pct"]))
    per_position_max_pct = Decimal(str(cfg["per_position_max_pct"]))
    reserve_amount = total * reserve_pct
    deployable = total - reserve_amount
    per_position_max_amount = total * per_position_max_pct
    strategies = cfg["strategies"]
    enabled = [s for s in strategies if s["enabled"]]
    weights = _normalized_weights(enabled)
    # One account and settlement currency per call. Pending orders are part of frozen cash.
    if cash is not None or account_id or currency or invested or pending or frozen:
        if not account_id or not currency or cash is None:
            raise AllocationInvalid("account_id, currency and cash required together")
    locked = _number(frozen, "frozen", minimum=Decimal(0))
    free = (
        None
        if cash is None
        else max(
            Decimal(0),
            _number(cash, "cash", minimum=Decimal(0)) - locked - reserve_amount,
        )
    )
    invested, pending = invested or {}, pending or {}
    names = {s["name"] for s in strategies}
    if (set(invested) | set(pending)) - names:
        raise AllocationInvalid("unknown strategy in invested or pending")
    used = {
        name: _number(invested.get(name, 0), "invested", minimum=Decimal(0))
        for name in names
    }
    orders = {
        name: _number(pending.get(name, 0), "pending", minimum=Decimal(0))
        for name in names
    }
    if sum(orders.values()) > locked:
        raise AllocationInvalid("pending amounts exceed frozen cash")
    remaining = {
        name: max(Decimal(0), deployable * weight - used[name] - orders[name])
        for name, weight in weights.items()
    }
    demand = sum(remaining.values())
    if free is not None:
        free = min(
            free, max(Decimal(0), deployable - sum(used.values()) - locked), demand
        )
    rows: list[dict[str, Any]] = []
    allocated_total = Decimal("0")
    for strategy in strategies:
        name = strategy["name"]
        if not strategy["enabled"]:
            rows.append(
                {
                    "name": name,
                    "enabled": False,
                    "weight": strategy["weight"],
                    "max_weight": strategy["max_weight"],
                    "normalized_weight": 0.0,
                    "max_positions": strategy["max_positions"],
                    "invested": float(used[name]),
                    "pending": float(orders[name]),
                    "available_amount": 0.0,
                    "allocated_amount": 0.0,
                    "per_position_cap": 0.0,
                }
            )
            continue
        weight = weights[name]
        allocated = deployable * weight
        available = (
            None
            if free is None
            else (free * remaining[name] / demand if demand else Decimal(0))
        )
        cap = min(
            per_position_max_amount, allocated if available is None else available
        )
        if strategy["max_positions"] is not None:
            cap = min(cap, allocated / Decimal(strategy["max_positions"]))
        allocated_total += allocated
        rows.append(
            {
                "name": name,
                "enabled": True,
                "weight": strategy["weight"],
                "max_weight": strategy["max_weight"],
                "normalized_weight": float(weight),
                "max_positions": strategy["max_positions"],
                "invested": float(used[name]),
                "pending": float(orders[name]),
                "available_amount": float(available) if available is not None else None,
                "allocated_amount": float(allocated),
                "per_position_cap": float(cap),
            }
        )
    total_with_reserve = allocated_total + reserve_amount
    return {
        "account_id": account_id,
        "currency": currency,
        "cash": cash,
        "frozen": float(locked),
        "available_cash": float(free) if free is not None else None,
        "owner_id": owner,
        "total_capital": float(total),
        "reserve_pct": cfg["reserve_pct"],
        "reserve_amount": float(reserve_amount),
        "deployable_amount": float(deployable),
        "per_position_max_pct": cfg["per_position_max_pct"],
        "per_position_max_amount": float(per_position_max_amount),
        "strategies": rows,
        "allocated_total": float(allocated_total),
        "total_with_reserve": float(total_with_reserve),
        "within_total_capital": total_with_reserve <= total,
    }


def _effective_as_of(as_of: date | datetime | None) -> datetime | None:
    if as_of is None:
        return None
    from src.server.services.rotation import decision_time, RotationInvalid

    try:
        return decision_time(as_of)
    except RotationInvalid as exc:
        raise AllocationInvalid(str(exc)) from exc


async def load_allocation_config(
    owner_id: str, *, as_of: date | datetime | None = None
) -> dict[str, Any]:
    """The owner's active allocation config from private assets.

    ``active_policies`` returns newest effective first; the first asset with a
    non-empty ``structured`` object is validated in full (no defaults).
    """
    owner = _validate_owner(owner_id)
    effective = _effective_as_of(as_of)
    from src.server.services import policy_evaluator, private_assets

    assets = await private_assets.active_policies(
        owner, as_of=effective, scope=POLICY_SCOPE
    )
    for asset in assets:
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if isinstance(structured, dict) and structured:
            config = validate_config(structured)
            await policy_evaluator.record_asset_use(
                owner, asset, "allocation:config", set()
            )
            return config
    raise AllocationConfigMissing(
        "no active allocation config: approve a private asset with scope "
        f"{POLICY_SCOPE} whose structured object holds reserve_pct, "
        "per_position_max_pct and strategies"
    )


async def plan_allocation(
    owner_id: str,
    total_capital: Any,
    *,
    config: Mapping[str, Any] | None = None,
    as_of: date | datetime | None = None,
    account_id: str | None = None,
    currency: str | None = None,
    cash: float | None = None,
    frozen: float = 0,
    invested: Mapping[str, float] | None = None,
    pending: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Plan an allocation; config is explicit or read from the owner's assets."""
    owner = _validate_owner(owner_id)
    if isinstance(total_capital, bool) or not isinstance(total_capital, (int, float)):
        raise AllocationInvalid("total_capital must be a number")
    if not math.isfinite(float(total_capital)) or float(total_capital) <= 0:
        raise AllocationInvalid("total_capital must be finite and > 0")
    cfg = (
        config
        if config is not None
        else await load_allocation_config(owner, as_of=as_of)
    )
    return compute_plan(
        owner,
        total_capital,
        cfg,
        account_id=account_id,
        currency=currency,
        cash=cash,
        frozen=frozen,
        invested=invested,
        pending=pending,
    )

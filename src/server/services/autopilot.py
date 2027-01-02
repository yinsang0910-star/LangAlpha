"""Autopilot: rotation -> allocation -> policy -> order execution, one cycle.

配置驱动 / config-driven:
- Every account, symbol, environment and size comes from the owner's active
  private asset(s) with scope ``{"autopilot": "config"}`` (structured) or an
  explicit ``config`` argument (tests / callers). One owner may have several
  active configs (``load_configs`` runs each; ``load_config`` is the first).
  Nothing is hardcoded and a missing config raises ``AutopilotConfigMissing``
  instead of guessing.
- Authorization / 授权口径: constraints live only in the owner's private
  assets, and ``policy_evaluator`` is deliberately allow-by-default (no
  matching asset -> ``allow``). Autopilot adds no hard "no policy => deny"
  rule: an action no asset covers is allowed. To get per-order confirmation
  ("授权甲"), approve a global ``require_approval`` fallback policy asset
  (empty scope, low priority); higher-priority scoped ``allow``/``deny``
  assets then override it where the owner wants. Evaluation follows the
  evaluator's convention: ``action="order.place"`` and context keys
  ``account`` (= config.account_id) and ``tool="place_order"``, plus
  symbol/market/side/qty/price/trd_env/cash/subject. Failed reads deny the
  action. Malformed rules are logged separately.
- Writes require a verified simulation account. Blocking orders are unique
  per owner, environment, account, symbol and side through cancellation.
- Market data is passed in (``snapshots``, ``bars_by_code``) so the cycle is
  testable without OpenD; ``scripts/ops/aodink_autopilot.py`` feeds live data.

Config shape / 配置形状 (unknown keys rejected; all required unless noted):
```json
{
  "enabled": true,                  // false -> cycle records a skipped run
  "trd_env": "SIMULATE",            // required; "SIMULATE"|"REAL", never defaulted
  "account_id": "90000001",         // Futu account id, int-convertible
  "symbols": ["HK.00700", "US.AAPL"],
  "total_capital": 100000,          // > 0, passed to allocation as total_capital
  "lot_size": {"HK": 100, "US": 1}, // per-market board lot, positive ints
  "order_type": "NORMAL",           // required; never defaulted
  "days": 90,                       // required bar lookback for the CLI
  "rotation_config": { ... },       // optional; else owner's rotation config asset
  "allocation_config": { ... },     // optional; else owner's allocation config asset
  "holdings": {"HK.00700": 100},    // optional symbol -> qty held, fallback without positions
  "paper_trial_id": "<uuid>",       // optional paper_trial to mirror fills into
  "risk": {"stop_pct": 0.05}        // optional; per-trade stop distance (0 < x < 1)
}
```

Cycle / 一轮流程:
1. ``enabled`` false -> a ``done`` run with ``summary.skipped = true``.
2. ``rotation.run_rotation`` scores the universe; ``current_symbols`` is the
   set of account holdings (config if omitted) so held codes can receive ``exit``/``hold``.
3. Size buys from the currency-matched ledger cash, strategy headroom and open
   buy reservations. Deduct each accepted order once. Never spend expected sales.
4. Skip ``exit`` without a holding. Otherwise qty is ``floor(holding / lot) * lot`` (SELL, never above
   the holding).
4b. Runtime risk overlay (``autopilot_risk``): the owner's active private
   asset with scope ``{"risk": "limits"}`` (or an explicit ``risk_config``)
   may trigger SELL intents for held symbols (stop loss / take profit / max
   holding days) and skip new BUY intents (daily / max drawdown; max drawdown
   with ``max_drawdown_halt_all`` also skips SELLs). It is applied after
   ``_intents`` and before order creation: risk SELLs go through the same
   sizing and blocking path (an existing rotation exit for the symbol wins,
   no duplicate), skipped intents and the verdict land in
   ``summary.skipped_intents`` / ``summary.risk``. No config or empty config
   records ``summary.risk.status = "unconfigured"`` and changes nothing; an
   invalid one is recorded as ``status = "invalid"`` and skipped (the cycle
   still rotates and sells). Missing ``opened_at`` for ``max_holding_days``
   falls back to the latest filled BUY order's timestamp. No denied state is
   invented. ``policy_evaluator`` still runs as before.
5. Before creating an order the cycle applies direction-aware blocking:
   ``enter`` (BUY) is skipped when the symbol is already in ``holdings`` or
   the owner has any blocking order for that symbol (either side, state in
   ``BLOCKING_STATES``); ``exit`` (SELL) is skipped only by an existing
   blocking SELL order for that symbol, never by a BUY. This keeps repeated
   cycles from re-buying while still letting a submitted buy be sold later.
6. Each remaining intent creates an ``autopilot_order`` (``proposed``) whose
   ``idempotency_key`` equals its own id, then calls
   ``policy_evaluator.evaluate(action="order.place", ...)``: ``allow`` ->
   ``approved`` and submitted when ``place=True``; with ``place=False`` a
   dry-run order lands in the non-blocking ``dry_run`` state instead of
   ``approved``, so a rehearsal never blocks a later real cycle;
   ``require_approval`` -> ``awaiting_approval``, ``deny`` (or a policy read
   error, fail closed) -> ``denied``.
7. Submission claims ``approved -> submitted`` with a guarded update before
   calling ``FutuOpenD.place_order``, so the same order can never be sent
   twice; the result lands ``submitted`` / ``deduped``. A timeout/connection
   failure classified ``outcome_unknown`` lands in ``outcome_unknown`` (not
   ``failed``) and keeps blocking new orders for that symbol until
   ``reconcile_order`` finds the broker order; other errors land ``failed``.
8. Each cumulative fill advances paper quantities and fees in the same
   transaction as the corresponding FIFO lots. Unpaired closes stay explicit.
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from typing import Any

from market_protocol.calendars import get_calendar
from market_protocol.enums import MarketPhase
from market_protocol.symbology import market_home
from mcp_servers.futu_opend.adapter import (
    FutuOpenD,
    contract_multiplier,
    is_option,
    require_write_env,
    round_price,
    verify_write_account,
)

from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    compute_fee,
)
from src.server.services import (
    allocation,
    autopilot_risk,
    ledger,
    policy_evaluator,
    rotation,
)
from src.server.services.brokerage_orders.futu import _status as futu_status

CONFIG_SCOPE = {"autopilot": "config"}
TRD_ENVS = ("SIMULATE", "REAL")
STATES = (
    "proposed",
    "awaiting_approval",
    "approved",
    "submitted",
    "deduped",
    "outcome_unknown",
    "cancelling",
    "failed",
    "rejected",
    "denied",
    "filled",
    "cancelled",
    "dry_run",
)
_BROKER_STATES = ("submitted", "deduped", "outcome_unknown", "cancelling")
#: States that block a new order for the same owner+symbol (open/submitted).
BLOCKING_STATES = (
    "proposed",
    "awaiting_approval",
    "approved",
    "submitted",
    "deduped",
    "outcome_unknown",
    "cancelling",
)
#: Days of broker order history ``reconcile_order`` searches.
RECONCILE_LOOKBACK_DAYS = 7
#: Waits before retrying a submit whose broker dedupe scan hit Futu's order
#: query rate limit (10 per 30s). Technical pacing only, not a business cap.
SUBMIT_RETRY_DELAYS = (15.0, 30.0)
_RATE_LIMIT_HINTS = ("频率", "frequency", "rate limit", "too many requests")
_CONFIG_KEYS = frozenset(
    {
        "enabled",
        "trd_env",
        "account_id",
        "symbols",
        "universe",
        "total_capital",
        "lot_size",
        "order_type",
        "days",
        "rotation_config",
        "allocation_config",
        "holdings",
        "paper_trial_id",
        "risk",
    }
)
_REQUIRED_KEYS = (
    "enabled",
    "trd_env",
    "account_id",
    "symbols",
    "total_capital",
    "lot_size",
    "order_type",
    "days",
)


class AutopilotError(Exception):
    """A refused autopilot operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class AutopilotInvalid(AutopilotError):
    def __init__(self, message: str):
        super().__init__("invalid", message)


class AutopilotConfigMissing(AutopilotInvalid):
    def __init__(self, message: str):
        super().__init__(message)
        self.code = "config_missing"


class AutopilotForbidden(AutopilotError):
    def __init__(self, message: str = "Autopilot order belongs to another owner"):
        super().__init__("forbidden", message)


class AutopilotNotFound(AutopilotError):
    def __init__(self, message: str = "Autopilot order not found"):
        super().__init__("not_found", message)


class AutopilotConflict(AutopilotError):
    def __init__(self, message: str):
        super().__init__("conflict", message)


def _db():
    from src.server.database import autopilot as db

    return db


def _now() -> datetime:
    return datetime.now(UTC)


def _adapter():
    from mcp_servers.futu_opend.adapter import OpenDConfig

    return FutuOpenD(OpenDConfig.from_env())


# -- config -----------------------------------------------------------------


def _reject_unknown(values: Mapping[str, Any], field: str) -> None:
    unknown = sorted(set(values) - _CONFIG_KEYS)
    if unknown:
        raise AutopilotInvalid(f"unknown {field} keys: {unknown}")


def _positive_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AutopilotInvalid(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise AutopilotInvalid(f"{field} must be finite and > 0")
    return number


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and normalize an autopilot config; raises ``AutopilotInvalid``."""
    if not isinstance(config, Mapping) or not config:
        raise AutopilotInvalid("autopilot config must be a non-empty object")
    _reject_unknown(config, "config")
    for key in _REQUIRED_KEYS:
        if key not in config:
            raise AutopilotInvalid(f"autopilot config missing '{key}'")

    enabled = config["enabled"]
    if not isinstance(enabled, bool):
        raise AutopilotInvalid("enabled must be true or false")

    trd_env = config["trd_env"]
    if not isinstance(trd_env, str) or trd_env.strip().upper() not in TRD_ENVS:
        raise AutopilotInvalid(f"trd_env must be one of {list(TRD_ENVS)}")
    trd_env = trd_env.strip().upper()

    raw_account = config["account_id"]
    if isinstance(raw_account, bool) or not isinstance(raw_account, (str, int)):
        raise AutopilotInvalid("account_id must be an integer account id")
    account_id = str(raw_account).strip()
    try:
        account_id = str(int(account_id))
    except ValueError:
        raise AutopilotInvalid("account_id must be an integer account id") from None

    raw_symbols = config["symbols"]
    if isinstance(raw_symbols, str) or not isinstance(raw_symbols, (list, tuple)):
        raise AutopilotInvalid("symbols must be a non-empty list of codes")
    symbols: list[str] = []
    for item in raw_symbols:
        if not isinstance(item, str) or not item.strip():
            raise AutopilotInvalid("symbols must contain non-empty strings")
        symbols.append(item.strip())
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        raise AutopilotInvalid("symbols must be a non-empty list of codes")

    total_capital = _positive_number(config["total_capital"], "total_capital")

    raw_lot = config["lot_size"]
    if not isinstance(raw_lot, Mapping) or not raw_lot:
        raise AutopilotInvalid("lot_size must be a non-empty object of market -> lots")
    lot_size: dict[str, int] = {}
    for market, lot in raw_lot.items():
        if not isinstance(market, str) or not market.strip():
            raise AutopilotInvalid("lot_size keys must be non-empty market codes")
        if isinstance(lot, bool) or not isinstance(lot, int) or lot < 1:
            raise AutopilotInvalid(f"lot_size.{market} must be an integer >= 1")
        lot_size[market.strip().upper()] = lot

    order_type = config["order_type"]
    if not isinstance(order_type, str) or not order_type.strip():
        raise AutopilotInvalid("order_type must be a non-empty string")
    order_type = order_type.strip().upper()

    days = config["days"]
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise AutopilotInvalid("days must be an integer >= 1")

    rotation_config = config.get("rotation_config")
    if rotation_config is not None:
        if not isinstance(rotation_config, Mapping):
            raise AutopilotInvalid("rotation_config must be an object")
        try:
            rotation_config = rotation.validate_config(rotation_config)
        except rotation.RotationInvalid as exc:
            raise AutopilotInvalid(f"rotation_config invalid: {exc}") from None
    allocation_config = config.get("allocation_config")
    if allocation_config is not None:
        if not isinstance(allocation_config, Mapping):
            raise AutopilotInvalid("allocation_config must be an object")
        try:
            allocation_config = allocation.validate_config(allocation_config)
        except allocation.AllocationInvalid as exc:
            raise AutopilotInvalid(f"allocation_config invalid: {exc}") from None

    raw_holdings = config.get("holdings", {})
    if not isinstance(raw_holdings, Mapping):
        raise AutopilotInvalid("holdings must be an object of symbol -> qty")
    holdings: dict[str, float] = {}
    for symbol, qty in raw_holdings.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise AutopilotInvalid("holdings keys must be non-empty symbols")
        if isinstance(qty, bool) or not isinstance(qty, (int, float)):
            raise AutopilotInvalid(f"holdings.{symbol} must be a number")
        if not math.isfinite(float(qty)) or float(qty) < 0:
            raise AutopilotInvalid(f"holdings.{symbol} must be finite and >= 0")
        holdings[symbol.strip()] = float(qty)

    raw_trial = config.get("paper_trial_id")
    paper_trial_id: str | None = None
    if raw_trial is not None and str(raw_trial).strip() != "":
        try:
            paper_trial_id = str(uuid.UUID(str(raw_trial).strip()))
        except (ValueError, AttributeError):
            raise AutopilotInvalid("paper_trial_id must be a UUID") from None

    raw_risk = config.get("risk")
    risk: dict[str, float] | None = None
    if raw_risk is not None:
        if not isinstance(raw_risk, Mapping):
            raise AutopilotInvalid("risk must be an object")
        unknown_risk = sorted(set(raw_risk) - {"stop_pct"})
        if unknown_risk:
            raise AutopilotInvalid(f"unknown risk keys: {unknown_risk}")
        if "stop_pct" not in raw_risk:
            raise AutopilotInvalid("risk.stop_pct is required when risk is set")
        stop_pct = raw_risk["stop_pct"]
        if isinstance(stop_pct, bool) or not isinstance(stop_pct, (int, float)):
            raise AutopilotInvalid("risk.stop_pct must be a number")
        stop_pct = float(stop_pct)
        if not math.isfinite(stop_pct) or not 0 < stop_pct < 1:
            raise AutopilotInvalid("risk.stop_pct must be in (0, 1)")
        risk = {"stop_pct": stop_pct}

    return {
        "enabled": enabled,
        "trd_env": trd_env,
        "account_id": account_id,
        "symbols": symbols,
        **({"universe": config["universe"]} if "universe" in config else {}),
        "total_capital": total_capital,
        "lot_size": lot_size,
        "order_type": order_type,
        "days": days,
        "rotation_config": rotation_config,
        "allocation_config": allocation_config,
        "holdings": holdings,
        "paper_trial_id": paper_trial_id,
        "risk": risk,
    }


async def load_configs(
    owner_id: str, *, as_of: datetime | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Valid active autopilot configs of the owner plus skipped-config errors.

    Each active asset with scope ``{"autopilot": "config"}`` whose
    ``structured`` object is non-empty is validated; an invalid asset is
    skipped with its error instead of failing the other valid configs. One
    owner may run several accounts/markets in parallel. Raises
    ``AutopilotConfigMissing`` only when no config is valid at all.
    """
    from src.server.services import private_assets

    assets = await private_assets.active_policies(
        owner_id, as_of=as_of, scope=CONFIG_SCOPE
    )
    configs: list[dict[str, Any]] = []
    errors: list[str] = []
    seen = set()
    for index, asset in enumerate(assets):
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if not isinstance(structured, dict) or not structured:
            continue
        try:
            configs.append(validate_config(structured))
            await policy_evaluator.record_asset_use(
                owner_id, asset, "autopilot:config", seen
            )
        except AutopilotInvalid as exc:
            asset_id = str(asset.get("asset_id") or asset.get("id") or f"#{index}")
            errors.append(f"{asset_id}: {exc}")
    if not configs:
        detail = f"; skipped invalid configs: {' | '.join(errors)}" if errors else ""
        raise AutopilotConfigMissing(
            "no valid active autopilot config: approve a private asset with "
            f"scope {CONFIG_SCOPE} whose structured object holds {', '.join(_REQUIRED_KEYS)}"
            + detail
        )
    return configs, errors


async def load_config(owner_id: str, *, as_of: datetime | None = None) -> dict[str, Any]:
    """The owner's first valid active autopilot config (invalid ones skipped)."""
    configs, _ = await load_configs(owner_id, as_of=as_of)
    return configs[0]


# -- cycle ------------------------------------------------------------------


_UNSET = object()


def _apply_risk(
    *,
    cfg: Mapping[str, Any],
    intents: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    risk: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Overlay risk verdicts on rotation intents (no order states involved)."""
    if risk["block_all"]:
        reason = "risk: " + "; ".join(risk["block_all"])
        for intent in intents:
            skipped.append(
                {
                    "symbol": intent["symbol"],
                    "action": intent["action"],
                    "reason": reason,
                }
            )
        return [], skipped, []
    if risk["block_opens"]:
        reason = "risk: " + "; ".join(risk["block_opens"])
        kept: list[dict[str, Any]] = []
        for intent in intents:
            if intent["side"] == "BUY":
                skipped.append(
                    {
                        "symbol": intent["symbol"],
                        "action": intent["action"],
                        "reason": reason,
                    }
                )
            else:
                kept.append(intent)
        intents = kept
    sold = {
        str(intent["symbol"]).strip().upper()
        for intent in intents
        if intent["side"] == "SELL"
    }
    fresh: list[dict[str, Any]] = []
    deduped: list[dict[str, Any]] = []
    for exit_signal in risk["exits"]:
        symbol = str(exit_signal["symbol"]).strip().upper()
        if symbol in sold:
            deduped.append(
                {
                    "symbol": exit_signal["symbol"],
                    "reason": exit_signal["reason"],
                    "note": "already exiting from rotation",
                }
            )
        else:
            fresh.append(exit_signal)
    if fresh:
        # Reuse the rotation-exit sizing (lot floor, capped by holdings, no
        # snapshot -> skipped) so risk SELLs follow the exact same path.
        snapshots_by_code = {
            str(row["code"]).strip(): row
            for row in snapshots
            if isinstance(row, Mapping) and row.get("code") is not None
        }
        risk_intents, risk_skipped = _intents(
            cfg=cfg,
            rotation_items=[{"action": "exit", "code": e["symbol"]} for e in fresh],
            snapshots_by_code=snapshots_by_code,
        )
        intents.extend(risk_intents)
        skipped.extend(risk_skipped)
    return intents, skipped, deduped


def _merge_risk_entries(position_entries: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(position_entries, Mapping):
        return {}
    return {
        str(symbol).strip().upper(): value for symbol, value in position_entries.items()
    }


async def _with_filled_buy_entries(
    entries: dict[str, Any],
    db: Any,
    owner_id: str,
    holdings: Mapping[str, Any],
    account_id: str,
    trd_env: str,
) -> dict[str, Any]:
    """Fill missing ``opened_at`` from the owner's latest filled BUY order.

    Broker position rows usually carry no open date, so the filled BUY order's
    timestamp is the fallback (see ``db.latest_filled_buy_times``); an explicit
    ``position_entries`` value still wins.
    """
    wanted = {str(code).strip().upper() for code, qty in holdings.items() if qty > 0}
    times = await db.latest_filled_buy_times(owner_id, account_id, trd_env)
    merged = dict(entries)
    for symbol, when in times.items():
        key = str(symbol).strip().upper()
        if key not in wanted or when is None:
            continue
        existing = merged.get(key)
        if isinstance(existing, Mapping):
            merged[key] = {**existing, "opened_at": existing.get("opened_at") or when}
        elif existing is not None:
            merged[key] = {"cost_price": existing, "opened_at": when}
        else:
            merged[key] = {"opened_at": when}
    return merged


def _market(code: str, snapshot: Mapping[str, Any] | None) -> str:
    if snapshot is not None:
        raw = snapshot.get("market")
        if isinstance(raw, str) and raw.strip():
            return raw.strip().upper()
    if code.upper().startswith("CN."):
        return "CN"
    return ledger.order_market(
        {"code": code}, code.rsplit(".", 1)[-1].upper() if "." in code else ""
    )


def _price(snapshot: Mapping[str, Any] | None, *, sell: bool) -> float | None:
    if snapshot is None:
        return None
    fields = ("bid_price", "last_price") if sell else ("ask_price", "last_price")
    for field in fields:
        value = snapshot.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(value) and value > 0:
            return float(value)
    return None


async def _load_equity_series(
    owner_id: str, account_id: str, trd_env: str
) -> list[dict[str, Any]]:
    """Recorded account equity points for the risk overlay's drawdown rules."""
    return await ledger.equity_series(owner_id, int(account_id), trd_env)


def _futu_order_id(orders: Any) -> str | None:
    if not isinstance(orders, Sequence) or isinstance(orders, (str, bytes)):
        return None
    for row in orders:
        if not isinstance(row, Mapping):
            continue
        for key in ("order_id", "order_id_ex"):
            value = row.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return None


def _intents(
    *,
    cfg: Mapping[str, Any],
    rotation_items: Sequence[Mapping[str, Any]],
    snapshots_by_code: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Size exits here. Buys are sized after risk and duplicate checks."""
    holdings = cfg.get("holdings") or {}
    intents: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for item in rotation_items:
        action = item.get("action")
        if action not in ("enter", "exit"):
            continue
        code = str(item.get("code") or "").strip()
        snap = snapshots_by_code.get(code)
        price = _price(snap, sell=action == "exit")
        market = _market(code, snap)
        price = round_price(market, price, code=code) if price is not None else None
        spec = next(
            (
                snap[key]
                for key in (
                    "option_contract_multiplier",
                    "option_contract_size",
                    "contract_multiplier",
                    "contract_size",
                )
                if snap and snap.get(key) not in (None, "N/A", "", 0)
            ),
            None,
        )
        multiplier = contract_multiplier(code, spec)
        lot = (snap or {}).get("lot_size")
        if type(lot) in (int, float) and lot > 0 and lot % 1 == 0:
            lot = int(lot)
        else:
            lot = cfg["lot_size"].get(market)
        reason: str | None = None
        qty = 0.0
        if not price:
            reason = "no snapshot last_price"
        elif lot is None:
            reason = f"no lot_size for market {market or '(none)'}"
        elif action == "exit":
            held = float(holdings.get(code) or 0.0)
            if held <= 0:
                reason = "no holding"
            else:
                qty = float(
                    (
                        Decimal(str(held)) / Decimal(lot)
                    ).to_integral_value(rounding=ROUND_FLOOR)
                    * lot
                )
                if qty > held:
                    qty = held
                if qty <= 0:
                    reason = f"holding {held} is below one lot ({lot})"
        if reason is not None:
            skipped.append({"symbol": code, "action": action, "reason": reason})
            continue
        intents.append(
            {
                "symbol": code,
                "market": market,
                "side": "BUY" if action == "enter" else "SELL",
                "lot": lot,
                "currency": (snap or {}).get("currency") or _currency(market),
                "action": action,
                "qty": qty,
                "price": price,
                "multiplier": multiplier,
            }
        )
    return intents, skipped


def _dealt_price(row: Mapping[str, Any]) -> float | None:
    value = row.get("dealt_avg_price")
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _dealt_fee(row: Mapping[str, Any]) -> float | None:
    """Broker-reported fee on a fill row, when the venue supplies one."""
    for key in ("fee_amount", "total_fee", "dealt_fee", "fee", "fees"):
        value = row.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number >= 0:
            return number
    return None


def _instrument_of(code: Any) -> str:
    """``option`` for a Futu option code, else ``stock``."""
    return "option" if is_option(str(code or "")) else "stock"


def _fill_fee(
    order: Mapping[str, Any],
    price: float,
    qty: float,
    actual_fee: float | None,
) -> tuple[float | None, str | None]:
    """Fee and its source for one fill leg; never an invented zero.

    Returns ``(None, None)`` when the fee cannot be determined (a market with
    no fee schedule and no broker-reported fee) so the caller can skip once.
    """
    if actual_fee is not None:
        return float(actual_fee), FeeMode.ACTUAL.value
    market = str(order.get("market") or "").strip().upper()
    if market not in ("HK", "US"):
        return None, None
    side = "buy" if order["side"] == "BUY" else "sell"
    breakdown = compute_fee(
        DEFAULT_FEE_SCHEDULE,
        market=market,
        instrument=_instrument_of(order.get("symbol") or order.get("code")),
        side=side,
        price=price,
        quantity=qty,
        multiplier=int(
            contract_multiplier(str(order["symbol"]), order.get("multiplier"))
        ),
        trade_date=autopilot_risk._date(order.get("filled_at"), market),
        mode=FeeMode.ESTIMATED,
    )
    return float(breakdown.total), FeeMode.ESTIMATED.value


def _open_risk(
    config: Mapping[str, Any] | None, price: float, qty: float, multiplier: float = 1
) -> tuple[float | None, float | None]:
    """(stop_price, new_risk) from ``config.risk.stop_pct``; None without it.

    ``new_risk`` is the fraction of account equity at risk
    (``price * qty * stop_pct / total_capital``), the L4 gate contract.
    """
    if not config:
        return None, None
    stop_pct = (config.get("risk") or {}).get("stop_pct")
    equity = config.get("total_capital")
    if stop_pct is None or not equity:
        return None, None
    stop_pct_f, equity_f = float(stop_pct), float(equity)
    if equity_f <= 0 or qty <= 0:
        return None, None
    return (
        price * (1.0 - stop_pct_f),
        (price * qty * multiplier * stop_pct_f) / equity_f,
    )


def _config_for_order(
    order: Mapping[str, Any], configs: Sequence[Mapping[str, Any]] | None
) -> Mapping[str, Any] | None:
    account = str(order.get("account_id") or "")
    for cfg in configs or ():
        if (
            str(cfg.get("account_id") or "") == account
            and cfg["trd_env"] == order["trd_env"]
        ):
            return cfg
    return None


async def _paper_delta(owner_id, order, config, conn):
    from src.server.services import paper_trials as paper

    total = Decimal(str(order["dealt_qty"]))
    qty = total - Decimal(str(order.get("paper_recorded_qty") or 0))
    avg = Decimal(str(order.get("dealt_avg_price") or 0))
    value = avg * total
    price = (value - Decimal(str(order.get("paper_recorded_value") or 0))) / qty
    if price <= 0 or not order.get("filled_at"):
        raise paper.PaperTrialInvalid("missing broker fill price or time")
    fee, source = _fill_fee(order, float(avg), float(total), order.get("actual_fee"))
    if fee is None:
        return {
            "paper_skipped_at": _now(),
            "error": f"paper_skipped: no fee source for market {order['market']!r} (order {order['id']})",
        }
    fees = Decimal(str(fee)) - Decimal(str(order.get("paper_recorded_fees") or 0))
    if fees < 0:
        raise paper.PaperTrialInvalid(
            "cumulative fee below recorded fees; reconcile prior charges"
        )
    account = order["account_id"]
    symbol = order["symbol"]
    trial_id = order.get("paper_trial_id") or config.get("paper_trial_id")
    paper_db = paper._db()
    if trial_id:
        trial = await paper_db.get_trial(owner_id, trial_id, conn=conn)
        if not trial or trial["account_id"] != account:
            raise paper.PaperTrialInvalid("paper trial account mismatch")
    else:
        trial = await paper.latest_trial_by_template(
            owner_id, "autopilot", state="running", account_id=account, conn=conn
        )
        if not trial and order["side"] == "BUY":
            trial = await paper.create_trial(
                owner_id,
                {
                    "name": "autopilot",
                    "template": "autopilot",
                    "account_id": account,
                    "symbols": config.get("symbols") or [symbol],
                },
                conn=conn,
            )
        trial_id = trial["id"] if trial else None
    at = order["filled_at"]
    if order["side"] == "BUY":
        multiplier = contract_multiplier(symbol, order.get("multiplier"))
        stop, risk = _open_risk(
            order.get("risk_basis") or config, float(price), float(qty), multiplier
        )
        await paper.record_open(
            owner_id,
            trial_id,
            {
                "symbol": symbol,
                "market": order["market"],
                "side": "long",
                "qty": float(qty),
                "entry_price": float(price),
                "entry_time": at,
                "fees": float(fees),
                "fee_source": source,
                "stop_price": stop,
                "new_risk": risk,
                "multiplier": multiplier,
            },
            conn=conn,
        )
    else:
        lots = (
            await paper_db.list_positions(owner_id, trial_id, status="open", conn=conn)
            if trial_id
            else []
        )
        remaining = qty
        for lot in lots:
            if (
                lot["symbol"].upper() != symbol.upper()
                or lot["side"] != "long"
                or lot["market"] != order["market"]
                or lot["entry_time"] > at
            ):
                continue
            part = min(remaining, Decimal(str(lot["qty"])))
            await paper.record_close(
                owner_id,
                trial_id,
                lot["id"],
                {
                    "qty": float(part),
                    "exit_price": float(price),
                    "exit_time": at,
                    "fees": float(fees * part / qty),
                    "fee_source": source,
                    "note": f"autopilot order {order['id']}",
                },
                conn=conn,
            )
            remaining -= part
            if not remaining:
                break
        if remaining:
            return {
                "paper_trial_id": trial_id,
                "paper_skipped_at": _now(),
                "paper_recorded_qty": total - remaining,
                "error": f"legacy_close: {remaining} unmatched {symbol} (order {order['id']})",
            }
    return {
        "paper_trial_id": trial_id,
        "paper_recorded_qty": total,
        "paper_recorded_value": value,
        "paper_recorded_fees": fee,
        "paper_recorded_at": _now(),
    }


async def _record_fill_in_paper(owner_id, order, *, db, config):
    try:
        async with db.paper_transaction(owner_id, order) as (conn, current):
            if (
                not current
                or current.get("paper_skipped_at")
                or current["dealt_qty"] <= (current.get("paper_recorded_qty") or 0)
            ):
                return
            values = await _paper_delta(owner_id, current, config, conn)
            if (current.get("error") or "").startswith("paper record failed"):
                values.setdefault("error", None)
            marked = await db.update_order(
                owner_id,
                current["id"],
                from_states=(current["state"],),
                values=values,
                conn=conn,
            )
            if marked is None:
                raise AutopilotConflict("paper fill marker lost")
    except Exception as exc:
        await db.update_order(
            owner_id,
            order["id"],
            from_states=(order["state"],),
            values={"error": f"paper record failed: {type(exc).__name__}: {exc}"},
        )


def _unknown_write(exc: Exception) -> bool:
    return isinstance(exc, (TimeoutError, ConnectionError)) or getattr(
        exc, "code", None
    ) in ("outcome_unknown", "timeout", "connection")


def _is_rate_limited(exc: Exception) -> bool:
    # A write whose outcome is unknown must be reconciled, never retried.
    if _unknown_write(exc):
        return False
    text = f"{getattr(exc, 'message', '')} {exc}".lower()
    return any(hint in text for hint in _RATE_LIMIT_HINTS)


def _group(order):
    return str(order["account_id"]), order["trd_env"], order["market"]


def _matches(order, row):
    account = row.get("acc_id", row.get("account_id"))
    if account is not None and str(account) != order["account_id"]:
        return False
    if row.get("trd_env") and row["trd_env"] != order["trd_env"]:
        return False
    if ledger.order_market(row, order["market"]) != order["market"]:
        return False
    broker_id = _futu_order_id([row])
    if broker_id and order.get("futu_order_id"):
        return broker_id == str(order["futu_order_id"])
    return row.get("remark") in (order["idempotency_key"], order["id"])


async def reconcile_open_orders(
    owner_id: str,
    *,
    adapter: Any | None = None,
    as_of: date | datetime | str | None = None,
    db_module: Any | None = None,
    history_cache: dict[tuple[str, str, str], list[Mapping[str, Any]]] | None = None,
    configs: Sequence[Mapping[str, Any]] | None = None,
    summary: list[dict[str, Any]] | None = None,
    order_id: str | None = None,
) -> list[dict[str, Any]]:
    """Query each account separately, retaining partial read failures and unresolved orders."""
    db = db_module or _db()
    groups = {}
    outstanding = await db.orders_in_states(owner_id, _BROKER_STATES)
    pending = await db.filled_orders_unrecorded(owner_id)
    # A terminal receipt can arrive before the broker publishes the execution price.
    outstanding.extend(
        o
        for o in pending
        if o["state"] not in _BROKER_STATES and not o.get("dealt_avg_price")
    )
    for order in outstanding:
        if order_id is None or order["id"] == order_id:
            groups.setdefault(_group(order), []).append(order)
    if not groups and not pending:
        return []
    if configs is None:
        try:
            configs, _ = await load_configs(
                owner_id, as_of=as_of if isinstance(as_of, datetime) else None
            )
        except AutopilotConfigMissing:
            configs = []
    api = adapter if adapter is not None else _adapter()
    updated = []
    for key, orders in groups.items():
        account, env, market = key
        today = autopilot_risk._date(as_of or _now(), market)
        start = min(
            [today - timedelta(days=RECONCILE_LOOKBACK_DAYS)]
            + [
                autopilot_risk._date(o.get("submitted_at") or o["created_at"], market)
                for o in orders
            ]
        )
        dates = {"start": start.isoformat(), "end": today.isoformat()}
        rows = []
        errors = []
        for name in ("orders", "order_history"):
            query = getattr(api, name, None)
            if not callable(query):
                continue
            try:
                if (
                    name == "order_history"
                    and history_cache is not None
                    and key in history_cache
                ):
                    batch = history_cache[key]
                else:
                    options = (
                        dates
                        if name == "order_history"
                        else {**dates, "refresh_cache": True}
                    )
                    batch = await asyncio.to_thread(
                        query, int(account), env, market, **options
                    )
                    if name == "order_history" and history_cache is not None:
                        history_cache[key] = batch or []
                rows.extend(batch or [])
            except Exception as exc:
                errors.append(f"{name} failed: {type(exc).__name__}: {exc}")
        updated.extend(
            await sync_broker_orders(
                owner_id,
                rows,
                db_module=db,
                configs=configs,
                adapter=api,
                orders=orders,
                query_error=" | ".join(errors),
                summary=summary,
                mirror=False,
            )
        )
    await _mirror_pending(owner_id, db, configs, order_id=order_id)
    return updated


async def _mirror_pending(
    owner_id,
    db,
    configs,
    *,
    order_id=None,
    scoped=False,
    paper_trial_id=None,
    symbols=None,
):
    for order in await db.filled_orders_unrecorded(owner_id):
        cfg = _config_for_order(order, configs)
        if (order_id and order["id"] != order_id) or (scoped and cfg is None):
            continue
        if order.get("dealt_avg_price") is None and order.get("error"):
            continue
        await _record_fill_in_paper(
            owner_id,
            order,
            db=db,
            config=cfg or {"paper_trial_id": paper_trial_id, "symbols": symbols},
        )


def _receipt_values(order, row, now):
    status = futu_status(row.get("order_status"))
    state = status.value if status in ("filled", "cancelled", "failed") else "submitted"
    if order["state"] not in _BROKER_STATES:
        state = order["state"]
    if state == "submitted" and (
        order["state"] == "cancelling"
        or str(row.get("order_status")).startswith("CANCELLING")
    ):
        state = "cancelling"
    before = Decimal(str(order.get("dealt_qty") or 0))
    qty = ledger._dec(row.get("dealt_qty"))
    if qty is None and row.get("order_status") == "FILLED_ALL":
        qty = Decimal(str(order["qty"]))
    market = order["market"]
    stamp = ledger.receipt_time(row, market)
    previous = order.get("broker_updated_at")
    values = {
        "state": state,
        "futu_order_id": _futu_order_id([row]) or order.get("futu_order_id"),
        "dealt_qty": max(before, qty or 0),
        "broker_updated_at": max(stamp, previous)
        if stamp and previous
        else stamp or previous,
    }
    if (
        qty
        and qty >= before
        and (
            qty > before
            or not previous
            or not order.get("dealt_avg_price")
            or (stamp and stamp >= previous)
        )
    ):
        if qty > before or not order.get("filled_at") or (stamp and not previous):
            values["filled_at"] = (
                ledger._dt(row.get("fill_time"), market) or stamp or now
            )
        if qty > before or _dealt_price(row):
            values["dealt_avg_price"] = _dealt_price(row)
        if qty > before or _dealt_fee(row) is not None:
            values["actual_fee"] = _dealt_fee(row)
    return values


async def sync_broker_orders(
    owner_id: str,
    broker_orders: Sequence[Mapping[str, Any]],
    *,
    db_module: Any | None = None,
    paper_trial_id: str | None = None,
    symbols: Sequence[str] | None = None,
    configs: Sequence[Mapping[str, Any]] | None = None,
    adapter: Any | None = None,
    orders: Sequence[Mapping[str, Any]] | None = None,
    query_error: str = "",
    summary: list[dict[str, Any]] | None = None,
    mirror: bool = True,
) -> list[dict[str, Any]]:
    """Reduce broker receipts per account before writing monotonic fills and mirroring their deltas."""
    db = db_module or _db()
    if orders is None:
        orders = await db.orders_in_states(owner_id, _BROKER_STATES)
        if configs is not None:
            configs = [validate_config(cfg) for cfg in configs]
            orders = [o for o in orders if _config_for_order(o, configs)]
    now = _now()
    changes = []
    fees = {}
    # An unscoped broker id can be shared by accounts. Never fan it out.
    by_order = {o["id"]: [] for o in orders}
    for row in broker_orders:
        if not isinstance(row, Mapping) or not (
            futu_status(row.get("order_status"))
            or (not row.get("order_status") and _futu_order_id([row]))
        ):
            continue
        candidates = [o for o in orders if _matches(o, row)]
        if len(candidates) > 1:
            candidates = [
                o
                for o in candidates
                if row.get("remark") in (o["id"], o["idempotency_key"])
            ]
        if len(candidates) == 1:
            by_order[candidates[0]["id"]].append(row)
    for order in orders:
        matches = by_order[order["id"]]
        error = query_error or None
        if matches:
            row = ledger.merge_receipts(matches, order["market"])
            values = _receipt_values(order, row, now)
            if (
                values["dealt_qty"] > (order.get("paper_recorded_qty") or 0)
                and values["futu_order_id"]
                and values.get("dealt_avg_price")
            ):
                fees.setdefault(_group(order), {})[values["futu_order_id"]] = values
        else:
            values = {}
            error = error or "not found in broker orders; reconcile before re-ordering"
        if not error and order.get("paper_skipped_at"):
            error = order.get("error")
        values.update(reconciled_at=now, error=error)
        changes.append((order, values))
    query = getattr(adapter, "order_fees", None)
    if callable(query):
        for (account, env, market), batch in fees.items():
            try:
                for fee_row in await asyncio.to_thread(
                    query, int(account), env, market, list(batch)
                ):
                    key = str(fee_row.get("order_id"))
                    if key in batch and _dealt_fee(fee_row) is not None:
                        batch[key]["actual_fee"] = _dealt_fee(fee_row)
            except Exception as exc:
                logging.getLogger(__name__).warning("Order fees unavailable: %s", exc)
    updated = []
    for order, values in changes:
        actual = values.get("actual_fee")
        price = values.get("dealt_avg_price") or order.get("dealt_avg_price")
        if actual is not None and price and values.get("dealt_qty"):
            if (
                order.get("actual_fee") is None
                and order.get("paper_recorded_qty") == values["dealt_qty"]
                and order.get("paper_recorded_fees") is not None
            ):
                estimate = float(order["paper_recorded_fees"])
            else:
                estimate, _ = _fill_fee(
                    {**order, **values}, float(price), float(values["dealt_qty"]), None
                )
            if estimate is not None:
                values["policy_verdict"] = {
                    **(order.get("policy_verdict") or {}),
                    "fee_comparison": {
                        "estimated_fee": estimate,
                        "actual_fee": float(actual),
                        "actual_minus_estimate": float(
                            Decimal(str(actual)) - Decimal(str(estimate))
                        ),
                    },
                }
        result = await db.update_order(
            owner_id, order["id"], from_states=(order["state"],), values=values
        )
        if result is None:
            continue
        if summary is not None:
            summary.append(
                {
                    "account_id": order["account_id"],
                    "trd_env": order["trd_env"],
                    "market": order["market"],
                    "order_id": order["id"],
                    "state": result["state"],
                    "matched": "state" in values,
                    "error": values["error"],
                    "checked_at": now.isoformat(),
                }
            )
        if any(
            order.get(k) != values[k]
            for k in ("state", "dealt_qty", "futu_order_id")
            if k in values
        ):
            updated.append(result)
    if mirror:
        await _mirror_pending(
            owner_id,
            db,
            configs,
            scoped=configs is not None,
            paper_trial_id=paper_trial_id,
            symbols=symbols,
        )
    return updated


async def _verify_write(api, order):
    account, env, _ = _group(order)
    require_write_env(account, env)
    # Native OpenD verifies on the same connection as the write, before unlocking.
    if type(api) is not FutuOpenD:
        verify_write_account(account, env, await asyncio.to_thread(api.list_accounts))


def _regular_session(market):
    home = market_home(market.lower())
    return bool(home and get_calendar(home[0]).phase_at(_now()) == MarketPhase.REGULAR)


def _broker_timing(result):
    data = vars(result) if isinstance(result, Exception) else result
    if not isinstance(data, Mapping):
        return {}
    return {k: data[k] for k in ("requested_at", "returned_at") if data.get(k)}


async def _cancel_submitted_order(owner_id, db, adapter, order, summary):
    values = {"state": "cancelling", "error": None}
    if order["side"] == "SELL":
        values["reprice_pending"] = True
    claimed = await db.update_order(
        owner_id,
        order["id"],
        from_states=("submitted",),
        values=values,
    )
    if not claimed:
        return False
    result = None
    try:
        await _verify_write(adapter, order)
        result = await asyncio.to_thread(
            adapter.cancel_order,
            int(order["account_id"]),
            order["trd_env"],
            order["market"],
            order_id=order["futu_order_id"],
        )
    except Exception as exc:
        result = exc
        uncertain = _unknown_write(exc)
        message = f"cancel failed: {type(exc).__name__}: {exc}"
        summary.setdefault("cancel_errors", []).append(
            {"order_id": order["id"], "error": message}
        )
        values.update(state="cancelling" if uncertain else "submitted", error=message)
        if order["side"] == "SELL":
            values["reprice_pending"] = uncertain
        await db.update_order(
            owner_id, order["id"], from_states=("cancelling",), values=values
        )
        return False
    finally:
        if timing := _broker_timing(result):
            summary.setdefault("cancellations", []).append(
                {"order_id": order["id"], **timing}
            )
    return True


async def _cancel_stale_buys(owner_id, db, adapter, cfg, intents, snapshots, summary):
    held = {
        code.strip().upper()
        for code, qty in cfg["holdings"].items()
        if float(qty or 0) > 0
    }
    active_buys = {
        intent["symbol"].strip().upper() for intent in intents if intent["side"] == "BUY"
    } - held
    for order in await db.orders_in_states(owner_id, ("submitted",)):
        if (
            str(order["account_id"]) != cfg["account_id"]
            or order["trd_env"] != cfg["trd_env"]
            or order["side"] != "BUY"
            or not order.get("futu_order_id")
            or not _regular_session(order["market"])
        ):
            continue
        code = order["symbol"]
        symbol = code.strip().upper()
        reason = "inactive_buy"
        if symbol in active_buys:
            quote = _price(snapshots.get(code) or snapshots.get(symbol), sell=False)
            price = round_price(order["market"], quote, code=code) if quote else None
            if not price or not 0 < float(order.get("price") or 0) < price:
                continue
            reason = "price_increased"
        if await _cancel_submitted_order(owner_id, db, adapter, order, summary):
            summary.setdefault("cancelled_buys", []).append(
                {"order_id": order["id"], "symbol": code, "reason": reason}
            )


async def _reprice_exits(owner_id, db, adapter, cfg, snapshots, summary):
    pending = {}
    for order in await db.reprice_orders(owner_id, cfg["account_id"], cfg["trd_env"]):
        code = order["symbol"]
        if order["state"] in ("cancelled", "filled"):
            pending[code] = order
            continue
        quote = _price(snapshots.get(code), sell=True)
        if (
            not quote
            or not order["price"]
            or not _regular_session(order["market"])
            or not callable(getattr(adapter, "cancel_order", None))
        ):
            continue
        price = round_price(order["market"], quote, code=code)
        if not price or price >= float(order["price"]):
            continue
        await _cancel_submitted_order(owner_id, db, adapter, order, summary)
    return pending


def _currency(market):
    return {"HK": "HKD", "US": "USD", "CN": "CNY"}.get(market)


def _single_market_currency(accounts, cfg, exposure):
    """OpenD can omit the settlement currency even on a single-market account."""
    markets = {
        market
        for account in accounts
        if str(account["acc_id"]) == cfg["account_id"]
        and account["trd_env"] == cfg["trd_env"]
        for market in account.get("markets") or ()
    }
    if len(markets) != 1:
        return None
    market = markets.pop()
    currency = _currency(market)
    if any(_market(code, None) != market for code in cfg["symbols"]):
        return None
    for row in exposure:
        if row.get("qty") and (
            _market(row.get("code") or "", None) != market
            or row.get("market") not in (None, "", market)
            or ledger._text(row.get("currency")) not in (None, currency)
        ):
            return None
    return currency


async def _account_plan(owner_id, cfg, at, snapshot, positions, db, frozen):
    """Use the ledger currency only. Untagged shared exposure follows the owner's weights."""
    config = cfg["allocation_config"] or await allocation.load_allocation_config(
        owner_id, as_of=at
    )
    weights = allocation._normalized_weights(
        [s for s in config["strategies"] if s["enabled"]]
    )
    currency = snapshot["currency"]
    invested, pending = {}, {}

    def assign(totals, amount, row):
        basis = row.get("risk_basis") or row.get("raw") or {}
        strategy = row.get("strategy") or basis.get("strategy")
        parts = basis.get("strategy_amounts") or (
            {strategy: 1} if strategy else weights
        )
        total = sum(Decimal(str(v)) for v in parts.values())
        if total <= 0:
            raise allocation.AllocationInvalid("strategy_amounts must sum to > 0")
        for name, value in parts.items():
            totals[name] = (
                totals.get(name, Decimal(0)) + amount * Decimal(str(value)) / total
            )

    for row in positions:
        market = _market(row.get("code") or "", row)
        position_currency = ledger._text(row.get("currency")) or _currency(market)
        if not row.get("qty") or position_currency != currency:
            continue
        value = ledger._dec(row.get("market_val"))
        if value is None:
            price = ledger._dec(row.get("nominal_price")) or ledger._dec(
                row.get("cost_price")
            )
            if price is None and row.get("qty"):
                return None
            value = (
                Decimal(str(row.get("qty") or 0))
                * (price or 0)
                * Decimal(
                    str(
                        contract_multiplier(
                            row["code"],
                            row.get("multiplier")
                            or row.get("option_contract_multiplier"),
                        )
                    )
                )
            )
        assign(invested, abs(value), row)

    local = Decimal(0)
    for row in await db.orders_in_states(owner_id, BLOCKING_STATES):
        if (
            str(row["account_id"]) != cfg["account_id"]
            or row["trd_env"] != cfg["trd_env"]
            or row["side"] != "BUY"
            or _currency(row["market"]) != currency
        ):
            continue
        outstanding = Decimal(str(row["qty"])) - Decimal(str(row.get("dealt_qty") or 0))
        if outstanding <= 0:
            continue
        if not row.get("price"):
            return None
        amount = (
            outstanding
            * Decimal(str(row["price"]))
            * Decimal(str(row.get("multiplier") or 1))
        )
        assign(pending, amount, row)
        # Orders not yet submitted at snapshot time cannot be in the broker freeze.
        submitted = row.get("submitted_at")
        if row["state"] not in _BROKER_STATES or (
            submitted and submitted > snapshot["observed_at"]
        ):
            local += amount
    pending = {k: float(v) for k, v in pending.items()}
    reserved = max(frozen + local, sum(Decimal(str(v)) for v in pending.values()))
    return await allocation.plan_allocation(
        owner_id,
        cfg["total_capital"],
        config=config,
        as_of=at,
        account_id=cfg["account_id"],
        currency=currency,
        cash=max(0.0, float(snapshot["cash"])),
        frozen=float(reserved),
        invested={k: float(v) for k, v in invested.items()},
        pending=pending,
    )


def _size_buy(intent, plan, remaining):
    if not plan or intent["currency"] != plan["currency"]:
        return "missing matching ledger cash, frozen funds or exposure"
    # Keep pro-rata shares exact: two rounded portions can otherwise lose a whole lot.
    caps = {
        row["name"]: min(remaining[row["name"]], Fraction(str(row["per_position_cap"])))
        for row in plan["strategies"]
        if row["enabled"]
    }
    combined = sum(caps.values())
    budget = min(Fraction(str(plan["per_position_max_amount"])), combined)
    unit_price = Fraction(str(intent["price"])) * Fraction(str(intent["multiplier"]))
    qty = (budget // (unit_price * intent["lot"])) * intent["lot"]
    if not qty:
        return f"per-position budget {budget:.2f} buys 0 lots at {intent['price']} (lot {intent['lot']})"
    amount = qty * unit_price
    intent["qty"] = qty
    intent["strategy_amounts"] = {
        k: amount * v / combined for k, v in caps.items() if v > 0
    }
    return None


async def cycle_symbols(cfg, api, held):
    from src.server.services import market_universe

    codes = []
    errors = {}
    if not isinstance(cfg["universe"], Mapping):
        return list(dict.fromkeys([*cfg["symbols"], *held])), {
            "universe": "expected market screens"
        }
    for market, screen in cfg["universe"].items():
        try:
            codes.extend(
                await asyncio.to_thread(
                    market_universe.stock_filter, api, market, screen
                )
            )
        except Exception as exc:
            errors[market] = str(exc)
    if errors:
        codes = cfg["symbols"]
    return list(dict.fromkeys([*codes, *held])), errors


async def sync_cycle(
    owner_id: str,
    *,
    snapshots: Sequence[Mapping[str, Any]],
    bars_by_code: Mapping[str, Any],
    as_of: date | str | datetime,
    config: Mapping[str, Any] | None = None,
    positions: Sequence[Mapping[str, Any]] | None = None,
    broker_orders: Sequence[Mapping[str, Any]] | None = None,
    place: bool = True,
    trigger: str = "manual",
    adapter: Any | None = None,
    db_module: Any | None = None,
    risk_config: Mapping[str, Any] | None | object = _UNSET,
    equity_series: Sequence[Mapping[str, Any]] | None = None,
    position_entries: Mapping[str, Any] | None = None,
    reconciliation=None,
    universe_errors=None,
) -> dict[str, Any]:
    """Run one rotation -> allocation -> policy -> execution cycle.

    Pass an aware timestamp for a live decision. A historical date alone means midnight UTC.
    Returns ``{"run", "orders", "rotation_run", "summary"}``. ``place=False``
    is the dry-run: allowed orders land in the non-blocking ``dry_run`` state
    and no adapter is called. ``risk_config`` defaults to the owner's risk
    limits asset. An explicit mapping overrides it, with the account stop
    as fallback when no separate stop-loss fraction was supplied. ``positions`` supply ``cost_price`` (and
    optional ``opened_at``); ``position_entries`` / ``equity_series`` are the
    injection points for entries and equity history, and for ``max_holding_days``
    a missing opened date falls back to the owner's latest filled BUY order for
    that symbol (see ``autopilot_risk``).
    """
    db = db_module or _db()
    at = rotation.decision_time(as_of)
    if isinstance(as_of, datetime):
        at = as_of  # Preserve the exchange zone as well as the instant.
    cfg = validate_config(
        config if config is not None else await load_config(owner_id, as_of=at)
    )
    run = await db.create_run(owner_id, trigger=trigger)
    summary: dict[str, Any] = {
        "skipped": False,
        "outcome_counts": dict.fromkeys(
            ("entered", "skipped", "denied", "submitted", "filled"), 0
        ),
        **({"universe_errors": universe_errors} if universe_errors else {}),
        "reconciliation": [
            {k: v for k, v in r.items() if k != "account_id"}
            for r in reconciliation or ()
        ],
        "rotation_run_id": None,
        "allocation": None,
        "skipped_intents": [],
        "orders": [],
    }
    orders: list[dict[str, Any]] = []
    rotation_run: dict[str, Any] | None = None
    try:
        if not cfg["enabled"]:
            summary["skipped"] = True
            summary["reason"] = "autopilot config enabled is false"
            final = await db.finish_run(
                owner_id,
                run["id"],
                status="done",
                summary=summary,
                error=None,
                finished_at=_now(),
            )
            return {
                "run": final,
                "orders": [],
                "rotation_run": None,
                "summary": summary,
            }

        if place and broker_orders is not None:
            await sync_broker_orders(
                owner_id,
                broker_orders,
                db_module=db,
                paper_trial_id=cfg.get("paper_trial_id"),
                symbols=cfg["symbols"],
                configs=[cfg],
                adapter=adapter,
                summary=summary["reconciliation"],
            )
        if broker_orders is not None:
            for check in summary["reconciliation"]:
                check.pop("account_id", None)
        snapshot = None
        if place or bars_by_code or positions or cfg["holdings"]:
            ledger_db = getattr(db, "ledger", None) or ledger._db()
            snapshot = await ledger.latest_snapshot(
                owner_id, int(cfg["account_id"]), cfg["trd_env"], db_module=ledger_db
            )
            if snapshot and snapshot["observed_at"] > at:
                snapshot = None
            if snapshot and positions is None:
                recorded = await ledger_db.list_snapshot_positions(
                    owner_id, snapshot["snapshot_id"]
                )
                if recorded:
                    positions = recorded
        if positions is not None:
            positions = [
                row
                for row in positions
                if str(row.get("acc_id", row.get("account_id", cfg["account_id"])))
                == cfg["account_id"]
                and row.get("trd_env", cfg["trd_env"]) == cfg["trd_env"]
            ]
            cfg["holdings"] = {}
            for row in positions:
                code = str(row.get("code") or "").strip().upper()
                qty = float(row.get("qty") or 0)
                if code and qty > 0:
                    cfg["holdings"][code] = qty
        holdings = cfg["holdings"]
        summary["holdings"] = holdings
        rotation_run = await rotation.run_rotation(
            owner_id,
            [symbol for symbol, qty in holdings.items() if qty > 0],
            snapshots,
            bars_by_code,
            at,
            config=cfg["rotation_config"],
            trigger="autopilot",
        )
        summary["rotation_run_id"] = rotation_run.get("id")
        items = list(rotation_run.get("items") or [])

        plan = None
        remaining = {}
        cash = None
        snapshots_by_code = {
            str(row["code"]).strip(): row for row in snapshots if row.get("code")
        }
        if snapshot and snapshot.get("cash") is not None:
            raw = snapshot.get("raw") or {}
            frozen = ledger._dec(raw.get("frozen_cash"))
            if frozen is not None and snapshot.get("currency"):
                cash = max(0.0, float(snapshot["cash"]) - float(frozen))
            if frozen is not None and any(
                item.get("action") == "enter" for item in items
            ):
                exposure = (
                    positions
                    if positions is not None
                    else [
                        {
                            "code": code,
                            "qty": qty,
                            "nominal_price": _price(
                                snapshots_by_code.get(code), sell=False
                            ),
                        }
                        for code, qty in holdings.items()
                        if qty > 0
                    ]
                )
                if not snapshot.get("currency") and not ledger._text(
                    raw.get("currency")
                ):
                    accounts = await ledger.list_accounts(owner_id, db_module=ledger_db)
                    snapshot = {
                        **snapshot,
                        "currency": _single_market_currency(accounts, cfg, exposure),
                    }
                if snapshot.get("currency"):
                    try:
                        plan = await _account_plan(
                            owner_id, cfg, at, snapshot, exposure, db, frozen
                        )
                    except allocation.AllocationInvalid as exc:
                        summary["allocation_error"] = str(exc)
                if plan:
                    summary["allocation"] = {
                        k: v
                        for k, v in plan.items()
                        if k not in ("owner_id", "account_id")
                    }
                    remaining = {
                        row["name"]: Fraction(str(row["available_amount"]))
                        for row in plan["strategies"]
                    }
                    summary["allocation"]["per_position_budget"] = min(
                        plan["per_position_max_amount"],
                        sum(row["per_position_cap"] for row in plan["strategies"]),
                    )
                    cash = max(0.0, plan["cash"] - plan["frozen"])
        pending = {}
        if place:
            adapter = adapter or _adapter()
            pending = await _reprice_exits(
                owner_id, db, adapter, cfg, snapshots_by_code, summary
            )
            for code, prior in pending.items():
                if positions is not None and code not in holdings:
                    await db.update_order(
                        owner_id,
                        prior["id"],
                        from_states=(prior["state"],),
                        values={"reprice_pending": False},
                    )

        intents, skipped = _intents(
            cfg=cfg,
            rotation_items=items,
            snapshots_by_code=snapshots_by_code,
        )
        summary["skipped_intents"] = skipped

        risk_positions = (
            list(positions)
            if positions is not None
            else [
                {"code": code, "qty": qty} for code, qty in holdings.items() if qty > 0
            ]
        )
        stop = (cfg.get("risk") or {}).get("stop_pct")
        try:
            risk_cfg = (
                await autopilot_risk.load_risk_config(owner_id, as_of=at)
                if risk_config is _UNSET
                else risk_config
            )
            risk_cfg = autopilot_risk.validate_config(risk_cfg or {})
            if stop is not None:
                risk_cfg.setdefault("stop_loss_pct", stop)
            if risk_cfg.get("stop_loss_pct") is not None:
                stop = risk_cfg["stop_loss_pct"]
            entries = _merge_risk_entries(position_entries)
            if risk_cfg.get("max_holding_days"):
                entries = await _with_filled_buy_entries(
                    entries, db, owner_id, holdings, cfg["account_id"], cfg["trd_env"]
                )
            if equity_series is None and (
                risk_cfg.get("daily_drawdown_pct") or risk_cfg.get("max_drawdown_pct")
            ):
                equity_series = await _load_equity_series(
                    owner_id, cfg["account_id"], cfg["trd_env"]
                )
            risk = autopilot_risk.evaluate(
                config=risk_cfg,
                positions=risk_positions,
                snapshots=snapshots,
                as_of=as_of if isinstance(as_of, date) else at,
                equity_series=equity_series,
                position_entries=entries,
            )
        except autopilot_risk.RiskInvalid as exc:
            # A bad risk asset must not take rotation or its sells down with
            # it: record it and run the cycle without the risk overlay.
            risk = {
                "status": "invalid",
                "notes": [f"risk: invalid config skipped: {exc}"],
                "exits": [],
                "block_opens": [],
                "block_all": [],
            }
        summary["risk"] = {
            "status": risk["status"],
            "notes": risk["notes"],
            "exits": risk["exits"],
            "block_opens": risk["block_opens"],
            "block_all": risk["block_all"],
            "deduped": [],
        }
        if risk["status"] == "active":
            intents, skipped, risk["deduped"] = _apply_risk(
                cfg=cfg,
                intents=intents,
                skipped=skipped,
                risk=risk,
                snapshots=snapshots,
            )
            summary["risk"]["deduped"] = risk["deduped"]

        if place and callable(getattr(adapter, "cancel_order", None)):
            await _cancel_stale_buys(
                owner_id, db, adapter, cfg, intents, snapshots_by_code, summary
            )

        used_assets = set()
        sellable = {
            str(p.get("code")).strip().upper(): p.get("can_sell_qty")
            for p in positions or ()
        }
        for intent in intents:
            prior = pending.get(intent["symbol"]) if intent["side"] == "SELL" else None
            if intent["side"] == "SELL":
                available = sellable.get(intent["symbol"].upper())
                if prior:
                    if prior["state"] == "filled":
                        skipped.append(
                            {
                                "symbol": intent["symbol"],
                                "action": "exit",
                                "reason": "reprice target already filled",
                            }
                        )
                        continue
                    if not _regular_session(intent["market"]) or available is None:
                        skipped.append(
                            {
                                "symbol": intent["symbol"],
                                "action": "exit",
                                "reason": "reprice awaits regular session and fresh sellable quantity",
                            }
                        )
                        continue
                    intent["qty"] = min(
                        intent["qty"], float(prior["qty"]) - float(prior["dealt_qty"])
                    )
                if available is not None:
                    intent["qty"] = min(intent["qty"], float(available))
                if intent["qty"] <= 0:
                    skipped.append(
                        {
                            "symbol": intent["symbol"],
                            "action": "exit",
                            "reason": "no quantity left to sell",
                        }
                    )
                    continue
            if (
                intent["action"] == "enter"
                and float(holdings.get(intent["symbol"]) or 0.0) > 0
            ):
                skipped.append(
                    {
                        "symbol": intent["symbol"],
                        "action": intent["action"],
                        "reason": "already in holdings",
                    }
                )
                continue
            existing = await db.blocking_order(
                owner_id,
                intent["symbol"],
                states=BLOCKING_STATES,
                account_id=cfg["account_id"],
                trd_env=cfg["trd_env"],
                side=None if intent["side"] == "BUY" else "SELL",
            )
            if existing is not None:
                skipped.append(
                    {
                        "symbol": intent["symbol"],
                        "action": intent["action"],
                        "reason": f"existing order {existing['id']} is {existing['state']}",
                    }
                )
                continue
            if intent["side"] == "BUY":
                reason = summary.get("allocation_error") or _size_buy(
                    intent, plan, remaining
                )
                if reason:
                    skipped.append(
                        {
                            "symbol": intent["symbol"],
                            "action": intent["action"],
                            "reason": reason,
                        }
                    )
                    continue
            order_id = str(uuid.uuid4())
            order = await db.create_order(
                owner_id,
                order_id=order_id,
                run_id=run["id"],
                symbol=intent["symbol"],
                market=intent["market"],
                side=intent["side"],
                qty=intent["qty"],
                price=intent["price"],
                order_type=cfg["order_type"],
                trd_env=cfg["trd_env"],
                account_id=cfg["account_id"],
                action=intent["action"],
                state="proposed" if place else "dry_run",
                paper_trial_id=cfg.get("paper_trial_id"),
                multiplier=intent["multiplier"],
                risk_basis={
                    "risk": {"stop_pct": stop},
                    "total_capital": cfg["total_capital"],
                    "strategy_amounts": {
                        k: float(v)
                        for k, v in intent.get("strategy_amounts", {}).items()
                    },
                },
                idempotency_key=order_id,
                created_at=_now(),
            )
            context = {
                "subject": "owner",
                "symbol": intent["symbol"],
                "market": intent["market"],
                "side": intent["side"],
                "qty": intent["qty"],
                "price": intent["price"],
                "trd_env": cfg["trd_env"],
                "account": cfg["account_id"],
                "tool": "place_order",
                "cash": cash,
            }
            try:
                evaluation = await policy_evaluator.evaluate(
                    action="order.place",
                    context=context,
                    owner_id=owner_id,
                    as_of=at,
                    used_assets=used_assets,
                    used_by=f"autopilot:{run['id']}",
                )
                verdict = evaluation.verdict
                verdict_json = evaluation.model_dump(mode="json")
            except policy_evaluator.PolicyEvaluationError as exc:
                verdict = "deny"
                verdict_json = {
                    "verdict": "deny",
                    "error": str(exc),
                    "matched": [],
                    "reasons": [],
                    "input_digest": None,
                }

            if not place or verdict == "allow":
                # A dry run records a non-blocking ``dry_run`` preview instead of
                # an ``approved`` order, so it never blocks a later real cycle.
                order = await db.update_order(
                    owner_id,
                    order_id,
                    from_states=("proposed" if place else "dry_run",),
                    values={
                        "state": "approved" if place else "dry_run",
                        "policy_verdict": verdict_json,
                        "decided_at": _now(),
                    },
                )
                if order is None:
                    raise AutopilotConflict("order state changed during evaluation")
                if place:
                    order = await submit_order(
                        order_id, owner_id, adapter=adapter, db_module=db
                    )
            elif verdict == "require_approval":
                order = await db.update_order(
                    owner_id,
                    order_id,
                    from_states=("proposed",),
                    values={
                        "state": "awaiting_approval",
                        "policy_verdict": verdict_json,
                    },
                )
            else:
                reasons = verdict_json.get("reasons") or []
                if not reasons and verdict_json.get("error"):
                    reasons = [str(verdict_json["error"])]
                order = await db.update_order(
                    owner_id,
                    order_id,
                    from_states=("proposed",),
                    values={
                        "state": "denied",
                        "policy_verdict": verdict_json,
                        "error": "policy denied: "
                        + ("; ".join(str(r) for r in reasons) or "denied"),
                    },
                )
            if order is None:
                raise AutopilotConflict("order state changed during evaluation")
            if prior and order["state"] in BLOCKING_STATES:
                await db.update_order(
                    owner_id,
                    prior["id"],
                    from_states=("cancelled",),
                    values={"reprice_pending": False},
                )
            if intent["side"] == "BUY" and (
                order["state"] in BLOCKING_STATES
                or order["state"] == "filled"
                or (not place and verdict == "allow")
            ):
                for name, amount in intent["strategy_amounts"].items():
                    remaining[name] -= amount
                    cash = max(0.0, cash - float(amount))
                summary["allocation"]["remaining_by_strategy"] = {
                    k: float(v) for k, v in remaining.items()
                }
            orders.append(order)
            summary["orders"].append(
                {
                    "order_id": order["id"],
                    **(order.get("policy_verdict") or {}).get("broker_timing", {}),
                    "symbol": order["symbol"],
                    "action": order["action"],
                    "side": order["side"],
                    "qty": float(order["qty"]),
                    "state": order["state"],
                }
            )

        counts = summary["outcome_counts"]
        counts["entered"] = len(orders)
        counts["skipped"] = len(skipped)
        for state in ("denied", "submitted", "filled"):
            counts[state] = sum(order["state"] == state for order in orders)
        counts["filled"] += sum(
            r.get("state") == "filled" for r in summary["reconciliation"]
        )
        final = await db.finish_run(
            owner_id,
            run["id"],
            status="done",
            summary=summary,
            error=None,
            finished_at=_now(),
        )
    except Exception as exc:
        await db.finish_run(
            owner_id,
            run["id"],
            status="failed",
            summary=summary,
            error=f"{type(exc).__name__}: {exc}",
            finished_at=_now(),
        )
        raise
    return {
        "run": final,
        "orders": orders,
        "rotation_run": rotation_run,
        "summary": summary,
    }


# -- order state machine ----------------------------------------------------


def _uuid_or_not_found(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        raise AutopilotNotFound() from None


async def _require_order(db: Any, owner_id: str, order_id: Any) -> dict[str, Any]:
    oid = _uuid_or_not_found(order_id)
    row = await db.get_order(owner_id, oid)
    if row is not None:
        return row
    owner = await db.order_owner(oid)
    if owner is not None and owner != owner_id:
        raise AutopilotForbidden()
    raise AutopilotNotFound()


async def submit_order(
    order_id: Any,
    owner_id: str,
    *,
    adapter: Any | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Send one approved order to OpenD with its id as idempotency key.

    Claims ``approved -> submitted`` with a guarded update before calling the
    adapter, so a second call (or a concurrent worker) cannot send again.
    Only verified simulation accounts may submit.
    """
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] != "approved":
        raise AutopilotConflict(
            f"order is {order['state']}; only an approved order can be submitted"
        )
    api = adapter if adapter is not None else _adapter()
    try:
        await _verify_write(api, order)
        account_id = int(order["account_id"])
    except Exception as exc:
        return await db.update_order(
            owner_id,
            order["id"],
            from_states=("approved",),
            values={"state": "failed", "error": f"{type(exc).__name__}: {exc}"},
        )
    claimed = await db.update_order(
        owner_id,
        order["id"],
        from_states=("approved",),
        values={
            "state": "submitted",
            "submitted_at": _now(),
            "price": round_price(order["market"], order["price"], code=order["symbol"]),
        },
    )
    if claimed is None:
        raise AutopilotConflict("order was already submitted or is no longer approved")
    attempt = 0
    while True:
        try:
            result = await asyncio.to_thread(
                api.place_order,
                account_id=account_id,
                trd_env=str(claimed["trd_env"]),
                market=str(claimed["market"]),
                code=str(claimed["symbol"]),
                trd_side=str(claimed["side"]),
                qty=float(claimed["qty"]),
                price=float(claimed["price"]) if claimed["price"] is not None else None,
                order_type=str(claimed["order_type"]),
                idempotency_key=str(claimed["id"]),
            )
            break
        except Exception as exc:
            # The pre-place dedupe scan can hit Futu's order-query rate limit
            # (10 per 30s); nothing was sent, so wait it out and retry.
            if attempt < len(SUBMIT_RETRY_DELAYS) and _is_rate_limited(exc):
                await asyncio.sleep(SUBMIT_RETRY_DELAYS[attempt])
                attempt += 1
                continue
            # A timeout/connection loss on a write may already have placed the
            # order: keep it open for reconciliation instead of failed (retryable).
            result = exc
            values = {
                "state": "outcome_unknown" if _unknown_write(exc) else "failed",
                "error": f"{type(exc).__name__}: {exc}",
            }
            break
    if isinstance(result, Mapping):
        values = {
            "state": "deduped" if result.get("deduplicated") else "submitted",
            "futu_order_id": _futu_order_id(result.get("orders")),
            "price": result.get("price", claimed.get("price")),
        }
    if timing := _broker_timing(result):
        values["policy_verdict"] = {
            **(claimed.get("policy_verdict") or {}),
            "broker_timing": timing,
        }
    return await db.update_order(
        owner_id, order["id"], from_states=("submitted",), values=values
    )


async def reconcile_order(
    order_id: Any,
    owner_id: str,
    *,
    adapter: Any | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] not in _BROKER_STATES:
        raise AutopilotConflict(
            f"order is {order['state']}; no outstanding broker result"
        )
    await reconcile_open_orders(
        owner_id, adapter=adapter, db_module=db, order_id=order["id"]
    )
    return await _require_order(db, owner_id, order_id)


async def approve_order(
    order_id: Any,
    owner_id: str,
    *,
    adapter: Any | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Owner approves an ``awaiting_approval`` order and submits it."""
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] != "awaiting_approval":
        raise AutopilotConflict(
            f"order is {order['state']}; only awaiting_approval can be approved"
        )
    approved = await db.update_order(
        owner_id,
        order["id"],
        from_states=("awaiting_approval",),
        values={"state": "approved", "decided_at": _now()},
    )
    if approved is None:
        raise AutopilotConflict("order state changed; approval not applied")
    return await submit_order(order["id"], owner_id, adapter=adapter, db_module=db)


async def reject_order(
    order_id: Any, owner_id: str, *, db_module: Any | None = None
) -> dict[str, Any]:
    """Owner rejects an ``awaiting_approval`` order."""
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] != "awaiting_approval":
        raise AutopilotConflict(
            f"order is {order['state']}; only awaiting_approval can be rejected"
        )
    rejected = await db.update_order(
        owner_id,
        order["id"],
        from_states=("awaiting_approval",),
        values={"state": "rejected", "decided_at": _now()},
    )
    if rejected is None:
        raise AutopilotConflict("order state changed; rejection not applied")
    return rejected


# -- reads ------------------------------------------------------------------


async def list_runs(
    owner_id: str, *, limit: int = 100, db_module: Any | None = None
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_runs(owner_id, limit=max(1, min(limit, 500)))


async def list_orders(
    owner_id: str,
    *,
    state: str | None = None,
    limit: int = 100,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    if state is not None and state not in STATES:
        raise AutopilotInvalid(f"state must be one of {list(STATES)}")
    return await (db_module or _db()).list_orders(
        owner_id, state=state, limit=max(1, min(limit, 500))
    )


__all__ = [
    "BLOCKING_STATES",
    "CONFIG_SCOPE",
    "RECONCILE_LOOKBACK_DAYS",
    "STATES",
    "TRD_ENVS",
    "AutopilotConfigMissing",
    "AutopilotConflict",
    "AutopilotError",
    "AutopilotForbidden",
    "AutopilotInvalid",
    "AutopilotNotFound",
    "approve_order",
    "list_orders",
    "list_runs",
    "load_config",
    "load_configs",
    "reconcile_open_orders",
    "reconcile_order",
    "reject_order",
    "submit_order",
    "sync_broker_orders",
    "sync_cycle",
    "validate_config",
]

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
  symbol/market/side/qty/price/trd_env/cash/subject. A policy read error or
  malformed asset is fail-closed (order ``denied``).
- No business cooldown or hard rejection lives here. The safety guards are:
  REAL without a valid 32-hex ``FUTU_TRADE_UNLOCK_PASSWORD_MD5`` in the
  environment is refused and marked ``failed``; and duplicate orders are
  blocked per direction (BUY: any blocking order or holding on that symbol;
  SELL: only a blocking SELL on that symbol). ``BLOCKING_STATES`` is
  ``proposed`` / ``awaiting_approval`` / ``approved`` / ``submitted`` /
  ``deduped`` / ``outcome_unknown``. Broker fills, cancellations and
  failures release submitted/deduped orders before rotation.
  Concurrency: the partial unique index ``uq_autopilot_order_open_side`` on
  ``(owner_id, symbol, side)`` for blocking states closes the concurrent
  check-then-create window for the same direction; a simultaneous BUY vs
  SELL from two schedulers is not locked (run one scheduler per owner).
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
  "days": 90,                       // optional bar lookback for the CLI, default 90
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
3. Per-position budget for ``enter`` actions: ``allocation.plan_allocation``
   with ``total_capital``; the budget is the smallest ``per_position_cap``
   among enabled strategies. ``qty = floor(budget / price / lot) * lot``; a
   non-positive qty is skipped with a reason, not ordered.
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
8. Broker fills are mirrored into the paper-trial ledger once per order
   (``autopilot_order.paper_recorded_at`` marks the write). Only a terminal
   ``filled`` row is recorded; partial fills are not written until filled. A
   BUY opens a long position, a SELL closes the oldest open long position for
   the symbol (whole position, sync time, fill price from
   ``dealt_avg_price`` else the order price). Fees are never written as 0:
   a broker row carrying ``total_fee``/``fee`` marks ``fee_source="actual"``;
   otherwise ``validation.fees.compute_fee`` estimates the Futu schedule
   (``fee_source="estimated"``) from fill price x quantity. Every SELL computes
   its closing fee the same way, and ``paper_trials.record_close`` recomputes
   ``net_return`` after both legs' fees. When the order's autopilot config has
   ``risk.stop_pct``, a BUY also records ``stop_price = entry * (1 - stop_pct)``
   and ``new_risk = entry * qty * stop_pct / total_capital`` (fraction of
   account equity, the L4 contract). Without ``risk.stop_pct`` no stop is
   invented: ``new_risk`` stays None so L4 reports it missing, never a pass.
   A SELL with no open paper position
   (a legacy holding) writes no trade: it is marked ``paper_skipped_at``
   with a ``legacy_close`` note in ``error`` and never retried. The trial is
   ``paper_trial_id`` from the config, or the owner's running
   ``template="autopilot"`` paper trial, created on first fill when absent.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    compute_fee,
)
from src.server.services import allocation, autopilot_risk, policy_evaluator, rotation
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
    "failed",
    "rejected",
    "denied",
    "filled",
    "cancelled",
    "dry_run",
)
_BROKER_STATES = ("submitted", "deduped")
#: States that block a new order for the same owner+symbol (open/submitted).
BLOCKING_STATES = (
    "proposed",
    "awaiting_approval",
    "approved",
    "submitted",
    "deduped",
    "outcome_unknown",
)
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
#: Futu option codes: `<underlying><YYMMDD><C|P><strike>` (e.g. US.AAPL250117C00200000).
_OPTION_CODE_RE = re.compile(r"^[A-Z0-9]{1,15}\d{6}[CP]\d+(?:\.\d+)?$")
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
    from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig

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
        int(account_id)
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

    days = config.get("days", 90)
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
    for index, asset in enumerate(assets):
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if not isinstance(structured, dict) or not structured:
            continue
        try:
            configs.append(validate_config(structured))
        except AutopilotInvalid as exc:
            asset_id = str(
                asset.get("asset_id") or asset.get("id") or f"#{index}"
            )
            errors.append(f"{asset_id}: {exc}")
    if not configs:
        detail = f"; skipped invalid configs: {' | '.join(errors)}" if errors else ""
        raise AutopilotConfigMissing(
            "no valid active autopilot config: approve a private asset with "
            f"scope {CONFIG_SCOPE} whose structured object holds enabled, "
            "account_id, symbols, total_capital and lot_size" + detail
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
            per_position_budget=None,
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
) -> dict[str, Any]:
    """Fill missing ``opened_at`` from the owner's latest filled BUY order.

    Broker position rows usually carry no open date, so the filled BUY order's
    timestamp is the fallback (see ``db.latest_filled_buy_times``); an explicit
    ``position_entries`` value still wins.
    """
    wanted = {str(code).strip().upper() for code, qty in holdings.items() if qty > 0}
    times = await db.latest_filled_buy_times(owner_id)
    merged = dict(entries)
    for symbol, when in times.items():
        key = str(symbol).strip().upper()
        if key not in wanted or when is None:
            continue
        existing = merged.get(key)
        if isinstance(existing, Mapping):
            merged[key] = {"opened_at": when, **existing}
        elif existing is not None:
            merged[key] = {"cost_price": existing, "opened_at": when}
        else:
            merged[key] = {"opened_at": when}
    return merged


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise AutopilotInvalid("as_of must be an ISO date or datetime") from None


def _market(code: str, snapshot: Mapping[str, Any] | None) -> str:
    if snapshot is not None:
        raw = snapshot.get("market")
        if isinstance(raw, str) and raw.strip():
            return raw.strip().upper()
    return code.rsplit(".", 1)[-1].upper() if "." in code else ""


def _price(snapshot: Mapping[str, Any] | None, *, sell: bool) -> float | None:
    if snapshot is None:
        return None
    fields = ("bid_price", "last_price") if sell else ("last_price",)
    for field in fields:
        value = snapshot.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(value) and value > 0:
            return float(value)
    return None


def _lots(amount: float, price: float, lot: int) -> float:
    lots = (
        Decimal(str(amount)) / Decimal(str(price)) / Decimal(lot)
    ).to_integral_value(rounding=ROUND_FLOOR)
    return float(lots) * lot


async def _load_equity_series(
    owner_id: str, account_id: str, trd_env: str
) -> list[dict[str, Any]]:
    """Recorded account equity points for the risk overlay's drawdown rules."""
    from src.server.services import ledger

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
    per_position_budget: float | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn rotation enter/exit actions into sized order intents."""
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
        lot = cfg["lot_size"].get(market)
        reason: str | None = None
        qty = 0.0
        if price is None:
            reason = "no snapshot last_price"
        elif lot is None:
            reason = f"no lot_size for market {market or '(none)'}"
        elif action == "enter":
            if per_position_budget is None:
                reason = "no allocation budget"
            else:
                qty = _lots(per_position_budget, price, lot)
                if qty <= 0:
                    reason = (
                        f"per-position budget {per_position_budget:.2f} buys "
                        f"0 lots at {price} (lot {lot})"
                    )
        else:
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
                "action": action,
                "qty": qty,
                "price": price,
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
    for key in ("total_fee", "dealt_fee", "fee", "fees"):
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
    symbol = str(code or "").strip().upper()
    if "." in symbol:
        prefix, rest = symbol.split(".", 1)
        symbol = rest if prefix in ("HK", "US") else prefix if rest in ("HK", "US") else symbol
    return "option" if _OPTION_CODE_RE.match(symbol) else "stock"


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
        mode=FeeMode.ESTIMATED,
    )
    return float(breakdown.total), FeeMode.ESTIMATED.value


def _open_risk(
    config: Mapping[str, Any] | None, price: float, qty: float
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
        (price * qty * stop_pct_f) / equity_f,
    )


def _config_for_order(
    order: Mapping[str, Any], configs: Sequence[Mapping[str, Any]] | None
) -> Mapping[str, Any] | None:
    account = str(order.get("account_id") or "")
    for cfg in configs or ():
        if str(cfg.get("account_id") or "") == account:
            return cfg
    return None


async def _resolve_paper_trial(
    owner_id: str,
    *,
    configured_id: str | None,
    symbols: Sequence[str],
    account_id: str | None,
) -> str:
    if configured_id:
        return configured_id
    from src.server.services import paper_trials as paper

    row = await paper.latest_trial_by_template(
        owner_id, "autopilot", state="running"
    )
    if row is None:
        # shortcut: two schedulers filling at once may create two auto trials;
        # run one scheduler per owner (already required by order dedupe).
        row = await paper.create_trial(
            owner_id,
            {
                "name": "autopilot",
                "template": "autopilot",
                "symbols": list(symbols),
                "account_id": account_id,
            },
        )
    return row["id"]


async def _record_fill_in_paper(
    owner_id: str,
    order: Mapping[str, Any],
    *,
    db: Any,
    fill_price: float | None = None,
    paper_trial_id: str | None = None,
    symbols: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    actual_fee: float | None = None,
) -> None:
    """Mirror one terminal filled autopilot order into the paper-trial ledger.

    Idempotent per order via ``paper_recorded_at``; a failure is stored in
    ``order.error`` and leaves the marker unset so the next sync retries.
    """
    if order.get("paper_recorded_at") is not None:
        return
    from src.server.services import paper_trials as paper

    try:
        price = fill_price
        if price is None and order.get("price") is not None:
            price = float(order["price"])
        if price is None or price <= 0:
            raise paper.PaperTrialInvalid("fill price is missing")
        qty = float(order.get("dealt_qty") or 0.0) or float(order["qty"])
        if qty <= 0:
            raise paper.PaperTrialInvalid("filled quantity is missing")
        at = _now()
        fees, fee_source = _fill_fee(order, price, qty, actual_fee)
        if fees is None:
            await db.update_order(
                owner_id,
                order["id"],
                from_states=("filled",),
                values={
                    "paper_skipped_at": at,
                    "error": (
                        f"paper_skipped: no fee source for market "
                        f"{order.get('market')!r} (order {order['id']})"
                    ),
                },
            )
            return
        if order["side"] == "BUY":
            trial_id = await _resolve_paper_trial(
                owner_id,
                configured_id=paper_trial_id,
                symbols=list(symbols) if symbols else [str(order["symbol"])],
                account_id=str(order.get("account_id") or "") or None,
            )
            stop_price, new_risk = _open_risk(config, price, qty)
            open_data: dict[str, Any] = {
                "symbol": order["symbol"],
                "market": order["market"],
                "side": "long",
                "qty": qty,
                "entry_price": price,
                "entry_time": at,
                "fees": fees,
                "fee_source": fee_source,
            }
            if stop_price is not None and new_risk is not None:
                open_data["stop_price"] = stop_price
                open_data["new_risk"] = new_risk
            await paper.record_open(owner_id, trial_id, open_data)
        else:
            # A SELL may close a legacy holding that has no paper position; do
            # not fabricate a trade, skip the writeback once with a marker so
            # it never retries every cycle.
            trial_id = paper_trial_id
            if not trial_id:
                existing = await paper.latest_trial_by_template(
                    owner_id, "autopilot", state="running"
                )
                trial_id = existing["id"] if existing else None
            positions = (
                (await paper.get_trial(owner_id, trial_id))["positions"]
                if trial_id
                else []
            )
            matching = [
                p
                for p in positions
                if p.get("status") == "open"
                and str(p.get("symbol") or "").strip().upper()
                == str(order["symbol"]).strip().upper()
            ]
            if not matching:
                await db.update_order(
                    owner_id,
                    order["id"],
                    from_states=("filled",),
                    values={
                        "paper_skipped_at": at,
                        "error": (
                            f"legacy_close: no open paper position for "
                            f"{order['symbol']} (order {order['id']}); "
                            "paper writeback skipped"
                        ),
                    },
                )
                return
            await paper.record_close(
                owner_id,
                trial_id,
                matching[0]["id"],
                {
                    "exit_price": price,
                    "exit_time": at,
                    "fees": fees,
                    "fee_source": fee_source,
                    "note": f"autopilot order {order['id']}",
                },
            )
        await db.update_order(
            owner_id,
            order["id"],
            from_states=("filled",),
            values={"paper_recorded_at": at},
        )
    except Exception as exc:
        await db.update_order(
            owner_id,
            order["id"],
            from_states=("filled",),
            values={
                "error": f"paper record failed: {type(exc).__name__}: {exc}",
            },
        )


def _is_rate_limited(exc: Exception) -> bool:
    # A write whose outcome is unknown must be reconciled, never retried.
    if getattr(exc, "code", None) == "outcome_unknown":
        return False
    text = f"{getattr(exc, 'message', '')} {exc}".lower()
    return any(hint in text for hint in _RATE_LIMIT_HINTS)


async def reconcile_open_orders(
    owner_id: str,
    *,
    adapter: Any | None = None,
    as_of: date | datetime | str | None = None,
    db_module: Any | None = None,
    history_cache: dict[tuple[str, str, str], list[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Sync every non-terminal order of the owner against broker history.

    Orders left open for an account/market the current config no longer
    covers are grouped by ``(account_id, trd_env, market)`` and looked up in
    broker order history; only fills/terminal states are applied, nothing is
    submitted. A query error for one group is ignored. When ``history_cache``
    is given, fetched history rows are stored by group for reuse in the same
    round.
    """
    db = db_module or _db()
    open_orders = await db.orders_in_states(
        owner_id, (*_BROKER_STATES, "outcome_unknown")
    )
    if not open_orders:
        return []
    api = adapter if adapter is not None else _adapter()
    history = getattr(api, "order_history", None)
    if not callable(history):
        return []
    today = _parse_date(as_of) if as_of is not None else _now().date()
    start = (today - timedelta(days=RECONCILE_LOOKBACK_DAYS)).isoformat()
    end = today.isoformat()
    groups = sorted(
        {
            (str(row["account_id"]), str(row["trd_env"]), str(row["market"]))
            for row in open_orders
        }
    )
    rows: list[Mapping[str, Any]] = []
    for account_id, trd_env, market in groups:
        key = (account_id, trd_env, market)
        if history_cache is not None and key in history_cache:
            rows.extend(history_cache[key])
            continue
        try:
            fetched = await asyncio.to_thread(
                history,
                int(account_id),
                trd_env,
                market,
                start=start,
                end=end,
            )
        except Exception:
            continue
        group_rows = (
            [row for row in fetched if isinstance(row, Mapping)]
            if isinstance(fetched, (list, tuple))
            else []
        )
        if history_cache is not None:
            history_cache[key] = group_rows
        rows.extend(group_rows)
    if not rows:
        return []
    return await sync_broker_orders(owner_id, rows, db_module=db)


async def sync_broker_orders(
    owner_id: str,
    broker_orders: Sequence[Mapping[str, Any]],
    *,
    db_module: Any | None = None,
    paper_trial_id: str | None = None,
    symbols: Sequence[str] | None = None,
    configs: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Apply one cumulative broker snapshot per open order, never sum fills.

    Filled orders are then mirrored into the paper-trial ledger once, with
    fees from ``configs``-matched risk settings and broker-reported actual fees
    when present.
    """
    db = db_module or _db()
    if configs is not None:
        configs = [validate_config(cfg) for cfg in configs]
    updated = []
    fill_prices: dict[str, float] = {}
    fill_fees: dict[str, float] = {}
    for order in await db.orders_in_states(owner_id, _BROKER_STATES):
        best = None
        fill_price = None
        fill_fee = None
        for row in broker_orders:
            broker_id = row.get("order_id") or row.get("order_id_ex")
            if not (
                (broker_id is not None and str(broker_id) == order["futu_order_id"])
                or row.get("remark") in (order["idempotency_key"], order["id"])
            ):
                continue
            status = futu_status(row.get("order_status"))
            if status is None:
                continue
            state = (
                status.value if status in ("filled", "cancelled", "failed") else "submitted"
            )
            raw_qty = row.get("dealt_qty")
            qty = Decimal(str(order["dealt_qty"] if raw_qty is None else raw_qty))
            # A terminal row wins over an older working snapshot, even on a tie.
            candidate = (state == "filled", state != "submitted", qty, state)
            if best is None or candidate > best:
                best = candidate
                fill_price = _dealt_price(row)
                fill_fee = _dealt_fee(row)
        if best is None:
            continue
        _, _, qty, state = best
        if state == order["state"] and qty == order["dealt_qty"]:
            continue
        result = await db.update_order(
            owner_id,
            order["id"],
            from_states=_BROKER_STATES,
            values={"state": state, "dealt_qty": qty},
        )
        if result is not None:
            updated.append(result)
            if state == "filled" and fill_price is not None:
                fill_prices[result["id"]] = fill_price
            if state == "filled" and fill_fee is not None:
                fill_fees[result["id"]] = fill_fee
    for order in await db.filled_orders_unrecorded(owner_id):
        await _record_fill_in_paper(
            owner_id,
            order,
            db=db,
            fill_price=fill_prices.get(order["id"]),
            paper_trial_id=paper_trial_id,
            symbols=symbols,
            config=_config_for_order(order, configs),
            actual_fee=fill_fees.get(order["id"]),
        )
    return updated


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
) -> dict[str, Any]:
    """Run one rotation -> allocation -> policy -> execution cycle.

    Returns ``{"run", "orders", "rotation_run", "summary"}``. ``place=False``
    is the dry-run: allowed orders land in the non-blocking ``dry_run`` state
    and no adapter is called. ``risk_config`` defaults to the owner's risk
    limits asset; pass ``None`` or ``{}`` to disable the risk overlay, or a
    mapping to apply it directly. ``positions`` supply ``cost_price`` (and
    optional ``opened_at``); ``position_entries`` / ``equity_series`` are the
    injection points for entries and equity history, and for ``max_holding_days``
    a missing opened date falls back to the owner's latest filled BUY order for
    that symbol (see ``autopilot_risk``).
    """
    db = db_module or _db()
    cfg = validate_config(config if config is not None else await load_config(owner_id))
    as_of_date = _parse_date(as_of)
    run = await db.create_run(owner_id, trigger=trigger)
    summary: dict[str, Any] = {
        "skipped": False,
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

        if broker_orders is not None:
            await sync_broker_orders(
                owner_id,
                broker_orders,
                db_module=db,
                paper_trial_id=cfg.get("paper_trial_id"),
                symbols=cfg["symbols"],
                configs=[cfg],
            )
        if positions is not None:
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
            as_of_date,
            config=cfg["rotation_config"],
            trigger="autopilot",
        )
        summary["rotation_run_id"] = rotation_run.get("id")
        items = list(rotation_run.get("items") or [])

        per_position_budget: float | None = None
        if any(item.get("action") == "enter" for item in items):
            plan = await allocation.plan_allocation(
                owner_id,
                cfg["total_capital"],
                config=cfg["allocation_config"],
                as_of=as_of_date,
            )
            caps = [
                float(row["per_position_cap"])
                for row in plan["strategies"]
                if row.get("enabled")
            ]
            per_position_budget = min(caps) if caps else 0.0
            summary["allocation"] = {
                "total_capital": plan["total_capital"],
                "deployable_amount": plan["deployable_amount"],
                "per_position_budget": per_position_budget,
            }

        snapshots_by_code: dict[str, Mapping[str, Any]] = {}
        for row in snapshots:
            if isinstance(row, Mapping) and row.get("code") is not None:
                snapshots_by_code[str(row["code"]).strip()] = row
        cancel = getattr(adapter, "cancel_order", None)
        if place and callable(cancel):
            for order in await db.orders_in_states(owner_id, ("submitted",)):
                if order["side"] != "SELL" or not order.get("futu_order_id"):
                    continue
                price = _price(snapshots_by_code.get(order["symbol"]), sell=True)
                limit = order["price"]
                if price is None or limit is None or price >= float(limit):
                    continue
                try:
                    await asyncio.to_thread(
                        cancel,
                        int(order["account_id"]),
                        order["trd_env"],
                        order["market"],
                        order_id=order["futu_order_id"],
                    )
                except Exception:
                    continue
                await db.update_order(
                    owner_id,
                    order["id"],
                    from_states=("submitted",),
                    values={
                        "state": "cancelled",
                        "error": f"repriced: limit {limit} > quote {price}",
                    },
                )

        intents, skipped = _intents(
            cfg=cfg,
            rotation_items=items,
            snapshots_by_code=snapshots_by_code,
            per_position_budget=per_position_budget,
        )
        summary["skipped_intents"] = skipped

        risk_positions = (
            list(positions)
            if positions is not None
            else [
                {"code": code, "qty": qty}
                for code, qty in holdings.items()
                if qty > 0
            ]
        )
        try:
            risk_cfg = (
                await autopilot_risk.load_risk_config(owner_id, as_of=as_of_date)
                if risk_config is _UNSET
                else risk_config
            )
            entries = _merge_risk_entries(position_entries)
            if isinstance(risk_cfg, Mapping) and risk_cfg.get("max_holding_days"):
                entries = await _with_filled_buy_entries(entries, db, owner_id, holdings)
            if (
                equity_series is None
                and isinstance(risk_cfg, Mapping)
                and (
                    risk_cfg.get("daily_drawdown_pct")
                    or risk_cfg.get("max_drawdown_pct")
                )
            ):
                equity_series = await _load_equity_series(
                    owner_id, cfg["account_id"], cfg["trd_env"]
                )
            risk = autopilot_risk.evaluate(
                config=risk_cfg,
                positions=risk_positions,
                snapshots=snapshots,
                as_of=as_of_date,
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

        for intent in intents:
            if intent["action"] == "enter" and float(
                holdings.get(intent["symbol"]) or 0.0
            ) > 0:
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
                state="proposed",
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
                "cash": cfg["total_capital"],
            }
            try:
                evaluation = await policy_evaluator.evaluate(
                    action="order.place", context=context, owner_id=owner_id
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

            if verdict == "allow":
                # A dry run records a non-blocking ``dry_run`` preview instead of
                # an ``approved`` order, so it never blocks a later real cycle.
                order = await db.update_order(
                    owner_id,
                    order_id,
                    from_states=("proposed",),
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
            orders.append(order)
            summary["orders"].append(
                {
                    "order_id": order["id"],
                    "symbol": order["symbol"],
                    "action": order["action"],
                    "side": order["side"],
                    "qty": float(order["qty"]),
                    "state": order["state"],
                }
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
    """Send one approved order to Futu OpenD (idempotency key = order id).

    Claims ``approved -> submitted`` with a guarded update before calling the
    adapter, so a second call (or a concurrent worker) cannot send again.
    Broker errors land in ``failed`` with the error text; a REAL order is
    refused without ``FUTU_TRADE_UNLOCK_PASSWORD_MD5`` in the environment.
    """
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] != "approved":
        raise AutopilotConflict(
            f"order is {order['state']}; only an approved order can be submitted"
        )
    if order["trd_env"] == "REAL":
        md5 = (os.environ.get("FUTU_TRADE_UNLOCK_PASSWORD_MD5") or "").strip()
        md5_error = None
        if not md5:
            md5_error = (
                "REAL order refused: FUTU_TRADE_UNLOCK_PASSWORD_MD5 is not set"
            )
        elif not _MD5_RE.match(md5):
            md5_error = (
                "REAL order refused: FUTU_TRADE_UNLOCK_PASSWORD_MD5 must be a "
                "32-character hex MD5"
            )
        if md5_error is not None:
            return await db.update_order(
                owner_id,
                order["id"],
                from_states=("approved",),
                values={
                    "state": "failed",
                    "submitted_at": _now(),
                    "error": md5_error,
                },
            )
    try:
        account_id = int(str(order["account_id"]).strip())
    except ValueError:
        return await db.update_order(
            owner_id,
            order["id"],
            from_states=("approved",),
            values={
                "state": "failed",
                "error": f"account_id is not an integer: {order['account_id']!r}",
            },
        )
    claimed = await db.update_order(
        owner_id,
        order["id"],
        from_states=("approved",),
        values={"state": "submitted", "submitted_at": _now()},
    )
    if claimed is None:
        raise AutopilotConflict("order was already submitted or is no longer approved")
    api = adapter if adapter is not None else _adapter()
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
            unknown = getattr(exc, "code", None) == "outcome_unknown"
            return await db.update_order(
                owner_id,
                order["id"],
                from_states=("submitted",),
                values={
                    "state": "outcome_unknown" if unknown else "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
    deduped = bool(result.get("deduplicated"))
    return await db.update_order(
        owner_id,
        order["id"],
        from_states=("submitted",),
        values={
            "state": "deduped" if deduped else "submitted",
            "futu_order_id": _futu_order_id(result.get("orders")),
        },
    )


async def reconcile_order(
    order_id: Any,
    owner_id: str,
    *,
    adapter: Any | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Resolve an ``outcome_unknown`` order against recent broker orders.

    Queries the broker order list over the last ``RECONCILE_LOOKBACK_DAYS``
    days (default 7) so an order placed near midnight is still found the next
    day. Looks for a broker row whose ``remark`` equals the order's
    ``idempotency_key`` (or whose ``order_id`` equals a recorded
    ``futu_order_id``). Found -> ``submitted`` with that broker id. Not found
    -> stays ``outcome_unknown`` (still blocking the symbol) with a note; the
    owner decides manually. A query error also leaves it ``outcome_unknown``.
    """
    db = db_module or _db()
    order = await _require_order(db, owner_id, order_id)
    if order["state"] != "outcome_unknown":
        raise AutopilotConflict(
            f"order is {order['state']}; only outcome_unknown can be reconciled"
        )
    api = adapter if adapter is not None else _adapter()
    today = _now().date()
    start = (today - timedelta(days=RECONCILE_LOOKBACK_DAYS)).isoformat()
    end = today.isoformat()
    try:
        account_id = int(str(order["account_id"]).strip())
        rows = list(
            await asyncio.to_thread(
                api.orders,
                account_id,
                str(order["trd_env"]),
                str(order["market"]),
                start=start,
                end=end,
                refresh_cache=True,
            )
            or []
        )
        # order_list_query only covers the current trading day; after a day
        # roll the order must be read from history to find its terminal state.
        history = getattr(api, "order_history", None)
        if callable(history):
            try:
                rows.extend(
                    await asyncio.to_thread(
                        history,
                        account_id,
                        str(order["trd_env"]),
                        str(order["market"]),
                        start=start,
                        end=end,
                    )
                    or []
                )
            except Exception:
                pass
    except Exception as exc:
        return (
            await db.update_order(
                owner_id,
                order["id"],
                from_states=("outcome_unknown",),
                values={
                    "error": f"reconcile failed: {type(exc).__name__}: {exc}"
                },
            )
            or order
        )
    match = None
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        remark = row.get("remark")
        broker_id = row.get("order_id")
        if remark in (order["idempotency_key"], order["id"]) or (
            order.get("futu_order_id") is not None
            and str(broker_id) == str(order["futu_order_id"])
        ):
            match = row
            break
    if match is None:
        return (
            await db.update_order(
                owner_id,
                order["id"],
                from_states=("outcome_unknown",),
                values={
                    "error": f"outcome_unknown: not found in broker orders "
                    f"since {start}; resolve manually before re-ordering"
                },
            )
            or order
        )
    return await db.update_order(
        owner_id,
        order["id"],
        from_states=("outcome_unknown",),
        values={
            "state": "submitted",
            "futu_order_id": _futu_order_id([match]),
            "error": None,
        },
    )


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

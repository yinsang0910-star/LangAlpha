"""Autopilot: rotation -> allocation -> policy -> order execution, one cycle.

配置驱动 / config-driven:
- Every account, symbol, environment and size comes from the owner's active
  private asset with scope ``{"autopilot": "config"}`` (structured) or an
  explicit ``config`` argument (tests / callers). Nothing is hardcoded and a
  missing config raises ``AutopilotConfigMissing`` instead of guessing.
- No business cooldown or hard rejection lives here: whether an order may be
  placed without asking is decided only by the owner's policy assets through
  ``policy_evaluator.evaluate(action="place_order", ...)``. The one safety
  guard is REAL without ``FUTU_TRADE_UNLOCK_PASSWORD_MD5`` in the environment,
  which refuses to send and marks the order ``failed``.
- Market data is passed in (``snapshots``, ``bars_by_code``) so the cycle is
  testable without OpenD; ``scripts/ops/aodink_autopilot.py`` feeds live data.

Config shape / 配置形状 (unknown keys rejected; all required unless noted):
```json
{
  "enabled": true,                  // false -> cycle records a skipped run
  "trd_env": "SIMULATE",            // optional, default "SIMULATE"; "SIMULATE"|"REAL"
  "account_id": "90000001",         // Futu account id, int-convertible
  "symbols": ["HK.00700", "US.AAPL"],
  "total_capital": 100000,          // > 0, passed to allocation as total_capital
  "lot_size": {"HK": 100, "US": 1}, // per-market board lot, positive ints
  "order_type": "NORMAL",           // optional, default "NORMAL"
  "days": 90,                       // optional bar lookback for the CLI, default 90
  "rotation_config": { ... },       // optional; else owner's rotation config asset
  "allocation_config": { ... },     // optional; else owner's allocation config asset
  "holdings": {"HK.00700": 100}     // optional symbol -> qty held, used for exits
}
```

Cycle / 一轮流程:
1. ``enabled`` false -> a ``done`` run with ``summary.skipped = true``.
2. ``rotation.run_rotation`` scores the universe; ``current_symbols`` is the
   set of configured holdings so held codes can receive ``exit``/``hold``.
3. Per-position budget for ``enter`` actions: ``allocation.plan_allocation``
   with ``total_capital``; the budget is the smallest ``per_position_cap``
   among enabled strategies. ``qty = floor(budget / price / lot) * lot``; a
   non-positive qty is skipped with a reason, not ordered.
4. ``exit`` actions need ``config.holdings``; without a holding they are
   skipped. With one, qty is ``floor(holding / lot) * lot`` (SELL, never above
   the holding).
5. Each intent creates an ``autopilot_order`` (``proposed``) whose
   ``idempotency_key`` equals its own id, then calls
   ``policy_evaluator.evaluate``: ``allow`` -> ``approved`` (and submitted
   when ``place=True``), ``require_approval`` -> ``awaiting_approval``,
   ``deny`` (or a policy read error, fail closed) -> ``denied``.
6. Submission claims ``approved -> submitted`` with a guarded update before
   calling ``FutuOpenD.place_order``, so the same order can never be sent
   twice; the result lands ``submitted`` / ``deduped`` / ``failed``.
"""

from __future__ import annotations

import asyncio
import math
import os
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from src.server.services import allocation, policy_evaluator, rotation

CONFIG_SCOPE = {"autopilot": "config"}
TRD_ENVS = ("SIMULATE", "REAL")
STATES = (
    "proposed",
    "awaiting_approval",
    "approved",
    "submitted",
    "deduped",
    "failed",
    "rejected",
    "denied",
)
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
    }
)
_REQUIRED_KEYS = ("enabled", "account_id", "symbols", "total_capital", "lot_size")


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

    trd_env = config.get("trd_env", "SIMULATE")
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

    order_type = config.get("order_type", "NORMAL")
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
        rotation_config = rotation.validate_config(rotation_config)
    allocation_config = config.get("allocation_config")
    if allocation_config is not None:
        if not isinstance(allocation_config, Mapping):
            raise AutopilotInvalid("allocation_config must be an object")
        allocation_config = allocation.validate_config(allocation_config)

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
    }


async def load_config(owner_id: str, *, as_of: datetime | None = None) -> dict[str, Any]:
    """The owner's active autopilot config from private assets.

    The first active asset with scope ``{"autopilot": "config"}`` whose
    ``structured`` object is non-empty is validated in full.
    """
    from src.server.services import private_assets

    assets = await private_assets.active_policies(
        owner_id, as_of=as_of, scope=CONFIG_SCOPE
    )
    for asset in assets:
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured")
        if isinstance(structured, dict) and structured:
            return validate_config(structured)
    raise AutopilotConfigMissing(
        "no active autopilot config: approve a private asset with scope "
        f"{CONFIG_SCOPE} whose structured object holds enabled, account_id, "
        "symbols, total_capital and lot_size"
    )


# -- cycle ------------------------------------------------------------------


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


def _price(snapshot: Mapping[str, Any] | None) -> float | None:
    if snapshot is None:
        return None
    value = snapshot.get("last_price")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _lots(amount: float, price: float, lot: int) -> float:
    lots = (
        Decimal(str(amount)) / Decimal(str(price)) / Decimal(lot)
    ).to_integral_value(rounding=ROUND_FLOOR)
    return float(lots) * lot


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
    snapshots: Sequence[Mapping[str, Any]],
    per_position_budget: float | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn rotation enter/exit actions into sized order intents."""
    snapshots_by_code: dict[str, Mapping[str, Any]] = {}
    for row in snapshots:
        if isinstance(row, Mapping) and row.get("code") is not None:
            snapshots_by_code[str(row["code"]).strip()] = row
    holdings = cfg.get("holdings") or {}
    intents: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for item in rotation_items:
        action = item.get("action")
        if action not in ("enter", "exit"):
            continue
        code = str(item.get("code") or "").strip()
        snap = snapshots_by_code.get(code)
        price = _price(snap)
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
                reason = "no holding in config.holdings"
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


async def sync_cycle(
    owner_id: str,
    *,
    snapshots: Sequence[Mapping[str, Any]],
    bars_by_code: Mapping[str, Any],
    as_of: date | str | datetime,
    config: Mapping[str, Any] | None = None,
    place: bool = True,
    trigger: str = "manual",
    adapter: Any | None = None,
    db_module: Any | None = None,
) -> dict[str, Any]:
    """Run one rotation -> allocation -> policy -> execution cycle.

    Returns ``{"run", "orders", "rotation_run", "summary"}``. ``place=False``
    is the dry-run: approved orders stay approved and no adapter is called.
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

        holdings = cfg["holdings"]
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

        intents, skipped = _intents(
            cfg=cfg,
            rotation_items=items,
            snapshots=snapshots,
            per_position_budget=per_position_budget,
        )
        summary["skipped_intents"] = skipped

        for intent in intents:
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
                "symbol": intent["symbol"],
                "market": intent["market"],
                "side": intent["side"],
                "qty": intent["qty"],
                "price": intent["price"],
                "trd_env": cfg["trd_env"],
                "account_id": cfg["account_id"],
                "cash": cfg["total_capital"],
            }
            try:
                evaluation = await policy_evaluator.evaluate(
                    action="place_order", context=context, owner_id=owner_id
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
                order = await db.update_order(
                    owner_id,
                    order_id,
                    from_states=("proposed",),
                    values={
                        "state": "approved",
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
    if order["trd_env"] == "REAL" and not (
        os.environ.get("FUTU_TRADE_UNLOCK_PASSWORD_MD5") or ""
    ).strip():
        return await db.update_order(
            owner_id,
            order["id"],
            from_states=("approved",),
            values={
                "state": "failed",
                "submitted_at": _now(),
                "error": "REAL order refused: FUTU_TRADE_UNLOCK_PASSWORD_MD5 is not set",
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
    except Exception as exc:
        return await db.update_order(
            owner_id,
            order["id"],
            from_states=("submitted",),
            values={"state": "failed", "error": f"{type(exc).__name__}: {exc}"},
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
    "CONFIG_SCOPE",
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
    "reject_order",
    "submit_order",
    "sync_cycle",
    "validate_config",
]

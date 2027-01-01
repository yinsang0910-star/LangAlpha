"""Futu OpenD (local adapter) orders: the ``futu_*`` tools as neutral orders.

The local OpenD server answers every tool with one envelope:
``{"ok": true, "data": ...}`` or ``{"ok": false, "error": {code, message}}``.
No SDK exception crosses the MCP boundary, so a refusal is a body, not a tool
error. ``trd_env`` (REAL or SIMULATE) travels with the request and says which
account's mode the order runs in; the write tools are single tools covering
both, so the ledger's approval mode is the conservative ``live`` and the
parsed request records the actual mode the call named. Every futu write thus
stops for approval, a ``SIMULATE`` order included; reading ``trd_env`` at the
gate is a follow-up.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from src.server.services.brokerage_capabilities import OrderAction, order_tool
from src.server.services.brokerage_orders.base import (
    MatchKey,
    OrderAdapter,
    ResultBody,
    StatusQuery,
    StatusReadError,
    VendorOrder,
    body_parts,
)
from src.server.services.brokerage_orders.models import (
    AttemptStatus,
    BrokerOrder,
    EquityRef,
    Failure,
    OrderMode,
    OrderOutcome,
)

VENDOR = "futu"
ORDERS_READ = "futu_orders"

_SIDES = {"BUY": "buy", "SELL": "sell"}
_TIF = {"DAY": "day", "GTC": "gtc"}
_SESSIONS = {"RTH": "rth", "NIGHT": "overnight"}
_ORDER_TYPES = {"MARKET": "market", "NORMAL": "limit"}

_STATUS = {
    "WAITING_SUBMIT": AttemptStatus.SUBMITTED,
    "SUBMITTING": AttemptStatus.SUBMITTED,
    "SUBMITTED": AttemptStatus.SUBMITTED,
    "FILLED_PART": AttemptStatus.PARTIALLY_FILLED,
    "FILLED_ALL": AttemptStatus.FILLED,
    "CANCELLING_PART": AttemptStatus.WORKING,
    "CANCELLING_ALL": AttemptStatus.WORKING,
    "CANCELLED_PART": AttemptStatus.CANCELLED,
    "CANCELLED_ALL": AttemptStatus.CANCELLED,
    "DELETED": AttemptStatus.CANCELLED,
    "DISABLED": AttemptStatus.CANCELLED,
    "FAILED": AttemptStatus.FAILED,
    "TIMEOUT": AttemptStatus.FAILED,
}
# Codes the adapter reports when a write never got an answer: the order may
# be in OpenD, so the attempt must stay unknown for reconciliation, never fail.
_UNKNOWN_CODES = frozenset({"outcome_unknown", "timeout", "connection"})


def _num(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except Exception:
        return str(value)


def _mode(trd_env: Any) -> OrderMode | None:
    env = str(trd_env or "").upper()
    if env == "SIMULATE":
        return OrderMode.PAPER
    if env == "REAL":
        return OrderMode.LIVE
    return None


def _status(word: Any) -> AttemptStatus | None:
    return _STATUS.get(str(word or "").upper())


class FutuOrderAdapter(OrderAdapter):
    """Local Futu OpenD through ``mcp_servers/futu_opend``'s ``futu_*`` tools."""

    vendor = VENDOR

    @staticmethod
    def check_write(account_id: Any, trd_env: str) -> None:
        # Parsing also serves historical REAL status queries. Gate dispatch only.
        from mcp_servers.futu_opend.adapter import require_write_env

        require_write_env(account_id, trd_env)

    def parse_request(self, tool: str, args: Mapping[str, Any]) -> BrokerOrder | None:
        entry = order_tool(VENDOR, tool)
        if entry is None:
            return None
        data = dict(args or {})
        trd_env = str(data.get("trd_env") or "")
        market = str(data.get("market") or "")
        idempotency_key = data.get("idempotency_key")
        extras: dict[str, Any] = {
            key: value
            for key, value in {
                "idempotency_key": idempotency_key,
                "market": market,
                "trd_env": trd_env,
                "op": data.get("op"),
            }.items()
            if value
        }
        mode = _mode(trd_env)
        account_ref = str(data.get("account_id") or "")
        if entry.action is OrderAction.PLACE:
            code = str(data.get("code") or "")
            return BrokerOrder(
                vendor=VENDOR,
                account_ref=account_ref,
                mode=mode,
                action=OrderAction.PLACE,
                asset_class="equity",
                instrument=EquityRef(symbol=code, venue=market) if code else None,
                side=_SIDES.get(str(data.get("trd_side") or "").upper()),
                qty=data.get("qty"),
                limit_price=data.get("price"),
                order_type=_ORDER_TYPES.get(str(data.get("order_type") or "").upper()),
                time_in_force=_TIF.get(str(data.get("time_in_force") or "").upper()),
                session=_SESSIONS.get(str(data.get("session") or "").upper()),
                note=data.get("remark"),
                extras=extras,
                raw=data,
            )
        action = (
            OrderAction.CANCEL
            if tool == "futu_cancel_order"
            or str(data.get("op") or "").upper() == "CANCEL"
            else entry.action
        )
        return BrokerOrder(
            vendor=VENDOR,
            account_ref=account_ref,
            mode=mode,
            action=action,
            target_ref=str(data.get("order_id") or ""),
            qty=data.get("qty"),
            limit_price=data.get("price"),
            extras=extras,
            raw=data,
        )

    def vendor_outcome(
        self,
        tool: str,
        envelope: dict[str, Any] | None,
        text: str,
        request: BrokerOrder | None,
    ) -> OrderOutcome:
        if not isinstance(envelope, Mapping):
            return OrderOutcome(status=AttemptStatus.UNKNOWN, raw={"text": text})
        if envelope.get("ok") is False:
            error = envelope.get("error")
            error = error if isinstance(error, Mapping) else {}
            code = str(error.get("code") or "") or None
            failure = Failure(
                kind="transport" if code in _UNKNOWN_CODES else "vendor",
                code=code,
                message=str(error.get("message") or "") or None,
            )
            status = (
                AttemptStatus.UNKNOWN
                if code in _UNKNOWN_CODES
                else AttemptStatus.REJECTED_BY_VENDOR
            )
            return OrderOutcome(
                status=status,
                raw_status=code,
                failure=failure,
                raw={"error": dict(error)},
            )
        data = envelope.get("data")
        rows = data.get("orders") if isinstance(data, Mapping) else data
        first = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], Mapping) else {}
        raw_status = str(first.get("order_status") or "") or None
        status = _status(raw_status)
        if status is None:
            status = AttemptStatus.SUBMITTED if rows else AttemptStatus.UNKNOWN
        order_id = first.get("order_id") or first.get("orderid")
        vendor_order_id = str(order_id) if order_id not in (None, "") else None
        if vendor_order_id is None and request is not None and request.target_ref:
            vendor_order_id = request.target_ref
        return OrderOutcome(
            status=status,
            raw_status=raw_status,
            vendor_order_id=vendor_order_id,
            filled_qty=first.get("dealt_qty"),
            avg_fill_price=first.get("dealt_avg_price"),
            raw=dict(data) if isinstance(data, Mapping) else {"data": data},
        )

    def vendor_error(
        self, envelope: Mapping[str, Any] | None, text: str
    ) -> Failure | None:
        # Every refusal arrives inside the ok/error body, never as a tool error.
        return None

    def status_query(
        self,
        order: BrokerOrder | None,
        *,
        vendor_order_id: str | None = None,
        route: Mapping[str, str] | None = None,
    ) -> StatusQuery | None:
        if order is None or not order.account_ref:
            return None
        extras = order.extras or {}
        market = str(route.get("market") if route and route.get("market") else extras.get("market") or "")
        venue = getattr(order.instrument, "venue", None)
        market = market or str(venue or "")
        if not market:
            return None
        order_id = vendor_order_id or order.target_ref or ""
        args: dict[str, Any] = {
            "account_id": int(order.account_ref) if order.account_ref.isdigit() else order.account_ref,
            "trd_env": str(extras.get("trd_env") or ("SIMULATE" if order.mode is OrderMode.PAPER else "REAL")),
            "market": market,
        }
        if order_id:
            args["order_id"] = order_id
        return StatusQuery(ORDERS_READ, args, carry={"market": market})

    def parse_status(self, query: StatusQuery, body: ResultBody) -> list[VendorOrder]:
        envelope, text = body_parts(body)
        if envelope is None:
            raise StatusReadError(text or "no envelope")
        if envelope.get("ok") is False:
            error = envelope.get("error")
            message = error.get("message") if isinstance(error, Mapping) else None
            raise StatusReadError(str(message or "futu read failed"))
        rows = envelope.get("data")
        if not isinstance(rows, list):
            raise StatusReadError("futu order list is not a list")
        orders: list[VendorOrder] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            order_id = row.get("order_id") or row.get("orderid")
            if order_id in (None, ""):
                continue
            status = _status(row.get("order_status")) or AttemptStatus.UNKNOWN
            outcome = OrderOutcome(
                status=status,
                raw_status=str(row.get("order_status") or "") or None,
                vendor_order_id=str(order_id),
                filled_qty=row.get("dealt_qty"),
                avg_fill_price=row.get("dealt_avg_price"),
                raw=dict(row),
            )
            key = MatchKey.of(
                idempotency_key=row.get("remark"),
                code=row.get("code"),
                side=_SIDES.get(str(row.get("trd_side") or "").upper()),
                qty=_num(row.get("qty")),
            )
            orders.append(
                VendorOrder(
                    vendor_order_id=str(order_id),
                    outcome=outcome,
                    match_key=key or None,
                )
            )
        return orders

    def match_key(self, order: BrokerOrder | None) -> MatchKey | None:
        if order is None:
            return None
        extras = order.extras or {}
        instrument = order.instrument
        return MatchKey.of(
            idempotency_key=str(extras.get("idempotency_key") or "") or None,
            code=getattr(instrument, "symbol", None),
            side=order.side,
            qty=_num(order.qty),
        )

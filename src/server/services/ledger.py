"""Account ledger: sync one OpenD snapshot per account, then reconcile it.

The sync reads accounts from the local Futu OpenD adapter (including REAL and
SIMULATE; it filters none), fetches funds, positions, today's orders and a
recent order-history window per account, upserts the ledger tables and writes
one snapshot bundle. A failed scope is recorded in the run's ``errors`` and
does not abort the other accounts or scopes.

Reconciliation only records findings; it never changes or blocks an order:
same-snapshot arithmetic (positions value vs snapshot market value; cash plus
market value vs total assets) within configurable tolerances, changes since
the previous snapshot (large cash swing, position quantity changes), and
clearly contradictory filled orders versus the observed position change.

Tolerances are constants (overridable by environment variables) and the values
applied are recorded inside each finding's ``detail.tolerance``.
"""

from __future__ import annotations

import asyncio
import math
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

# Configurable reconciliation thresholds (see ``recon_tolerances``).
RECON_ABS_TOLERANCE = Decimal("1.0")
RECON_REL_TOLERANCE = Decimal("0.005")
CASH_SWING_ABS = Decimal("10000")
ORDER_QTY_EPSILON = Decimal("0.000001")
DEFAULT_HISTORY_DAYS = 30

_TRADE_MARKETS = ("HK", "US", "CN", "SG", "JP", "AU", "CA", "MY")
_FUND_SUFFIX = "FUND"


def _db():
    from src.server.database import ledger as db

    return db


def _env_decimal(name: str, default: Decimal) -> Decimal:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return Decimal(raw)
    except InvalidOperation:
        return default


def recon_tolerances() -> dict[str, Decimal]:
    """Tolerances used by the checks, overridable by environment."""
    return {
        "abs": _env_decimal("LEDGER_RECON_ABS_TOLERANCE", RECON_ABS_TOLERANCE),
        "rel": _env_decimal("LEDGER_RECON_REL_TOLERANCE", RECON_REL_TOLERANCE),
        "cash_swing_abs": _env_decimal("LEDGER_RECON_CASH_SWING_ABS", CASH_SWING_ABS),
    }


# --- normalization ---------------------------------------------------------


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return Decimal(str(value))
    if isinstance(value, int):
        return Decimal(value)
    text = str(value).strip()
    if text in ("", "N/A", "None", "nan", "NaN"):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text in ("", "N/A", "None") else text


def _dt(value: Any) -> datetime | None:
    if value is None or value == "N/A" or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def normalize_account(row: dict[str, Any]) -> dict[str, Any]:
    auth = row.get("trdmarket_auth") or []
    return {
        "acc_id": int(row["acc_id"]),
        "trd_env": str(row.get("trd_env") or ""),
        "acc_type": _text(row.get("acc_type")),
        "markets": [str(m) for m in auth],
        "sim_acc_type": _text(row.get("sim_acc_type")),
        "raw": row,
    }


def normalize_funds(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "cash": _dec(row.get("cash")),
        "total_assets": _dec(row.get("total_assets")),
        "market_val": _dec(row.get("market_val")),
        "currency": _text(row.get("currency")),
        "raw": row,
    }


def normalize_position(row: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    return {
        "code": str(row.get("code") or ""),
        "qty": _dec(row.get("qty")) or Decimal("0"),
        "can_sell_qty": _dec(row.get("can_sell_qty")),
        "cost_price": _dec(row.get("cost_price")),
        "market_val": _dec(row.get("market_val")),
        "nominal_price": _dec(row.get("nominal_price")),
        "currency": _text(row.get("currency")),
        "as_of": as_of,
        "raw": row,
    }


def normalize_order(
    acc_id: int, trd_env: str, row: dict[str, Any], seen_at: datetime
) -> dict[str, Any]:
    remark = _text(row.get("remark"))
    return {
        "order_id": str(row.get("order_id") or ""),
        "code": _text(row.get("code")),
        "side": _text(row.get("trd_side")),
        "order_type": _text(row.get("order_type")),
        "qty": _dec(row.get("qty")),
        "price": _dec(row.get("price")),
        "status": _text(row.get("order_status")),
        "filled_qty": _dec(row.get("dealt_qty")),
        "avg_price": _dec(row.get("dealt_avg_price")),
        "created_at": _dt(row.get("create_time")),
        "updated_at": _dt(row.get("update_time")),
        "remark": remark,
        # The adapter writes the caller's idempotency key to OpenD's remark.
        "idempotency_key": remark,
        "raw": row,
        "last_seen_at": seen_at,
    }


# --- reconciliation --------------------------------------------------------


def _finding(kind: str, severity: str, detail: dict[str, Any]) -> dict[str, Any]:
    return {"kind": kind, "severity": severity, "detail": detail}


def reconcile_account(
    acc_id: int,
    trd_env: str,
    funds: dict[str, Any],
    positions: list[dict[str, Any]],
    orders: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    previous_positions: list[dict[str, Any]],
    *,
    tolerances: dict[str, Decimal] | None = None,
) -> list[dict[str, Any]]:
    """Findings for one account snapshot. Pure; never raises on missing fields."""
    tol = tolerances or recon_tolerances()
    abs_tol = Decimal(str(tol["abs"]))
    rel_tol = Decimal(str(tol["rel"]))
    cash_swing = Decimal(str(tol["cash_swing_abs"]))
    tol_detail = {"abs": float(abs_tol), "rel": float(rel_tol)}
    findings: list[dict[str, Any]] = []

    cash = _dec(funds.get("cash"))
    reported_mv = _dec(funds.get("market_val"))
    total_assets = _dec(funds.get("total_assets"))

    # 1. Same-snapshot consistency.
    positions_mv = sum(
        (_dec(p.get("market_val")) or Decimal("0") for p in positions),
        Decimal("0"),
    )
    position_currencies = sorted(
        {str(c) for p in positions if (c := p.get("currency"))}
    )
    snapshot_currency = funds.get("currency")
    cross_currency = snapshot_currency is not None and any(
        c != snapshot_currency for c in position_currencies
    )
    if cross_currency:
        # No FX conversion here: summing mixed-currency position values against
        # the snapshot's market value would be a false mismatch.
        findings.append(
            _finding(
                "cross_currency_positions",
                "info",
                {
                    "snapshot_currency": snapshot_currency,
                    "position_currencies": position_currencies,
                    "note": "position market values are not in the snapshot currency; not summed",
                },
            )
        )
    elif reported_mv is not None:
        diff = positions_mv - reported_mv
        limit = abs_tol + rel_tol * abs(reported_mv)
        if abs(diff) > limit:
            findings.append(
                _finding(
                    "snapshot_market_val_mismatch",
                    "warning",
                    {
                        "positions_market_val": float(positions_mv),
                        "snapshot_market_val": float(reported_mv),
                        "diff": float(diff),
                        "tolerance": {**tol_detail, "limit": float(limit)},
                    },
                )
            )
    if cash is not None and reported_mv is not None and total_assets is not None:
        expected_total = cash + reported_mv
        diff = expected_total - total_assets
        limit = abs_tol + rel_tol * abs(total_assets)
        if abs(diff) > limit:
            findings.append(
                _finding(
                    "snapshot_total_assets_mismatch",
                    "warning",
                    {
                        "cash": float(cash),
                        "market_val": float(reported_mv),
                        "expected_total_assets": float(expected_total),
                        "snapshot_total_assets": float(total_assets),
                        "diff": float(diff),
                        "tolerance": {**tol_detail, "limit": float(limit)},
                    },
                )
            )

    # 2. Changes since the previous snapshot.
    cur_by_code = {
        str(p.get("code")): _dec(p.get("qty")) or Decimal("0")
        for p in positions
        if p.get("code")
    }
    if previous is not None:
        prev_cash = _dec(previous.get("cash"))
        if prev_cash is not None and cash is not None:
            delta = cash - prev_cash
            if abs(delta) > cash_swing:
                findings.append(
                    _finding(
                        "cash_swing",
                        "warning",
                        {
                            "previous_cash": float(prev_cash),
                            "cash": float(cash),
                            "delta": float(delta),
                            "threshold": float(cash_swing),
                        },
                    )
                )
        prev_by_code = {
            str(p.get("code")): _dec(p.get("qty")) or Decimal("0")
            for p in previous_positions
            if p.get("code")
        }
        added = [
            {"code": code, "qty": float(qty)}
            for code, qty in cur_by_code.items()
            if code not in prev_by_code and qty != 0
        ]
        removed = [
            {"code": code, "qty": float(qty)}
            for code, qty in prev_by_code.items()
            if code not in cur_by_code and qty != 0
        ]
        changed = [
            {
                "code": code,
                "previous_qty": float(prev_by_code[code]),
                "current_qty": float(qty),
                "delta": float(qty - prev_by_code[code]),
            }
            for code, qty in cur_by_code.items()
            if code in prev_by_code and qty != prev_by_code[code]
        ]
        if added or removed or changed:
            findings.append(
                _finding(
                    "position_change",
                    "info",
                    {"added": added, "removed": removed, "changed": changed},
                )
            )

        # 3. Filled orders since the previous snapshot vs observed position change.
        prev_at = _dt(previous.get("observed_at"))
        expected: dict[str, Decimal] = {}
        evidence: dict[str, list[dict[str, Any]]] = {}
        for order in orders:
            filled = _dec(order.get("filled_qty")) or Decimal("0")
            if filled <= 0:
                continue
            side = (order.get("side") or "").upper()
            if side in ("BUY", "BUY_BACK"):
                sign = Decimal("1")
            elif side in ("SELL", "SELL_SHORT"):
                sign = Decimal("-1")
            else:
                continue
            code = order.get("code")
            when = order.get("updated_at") or order.get("created_at")
            if not code:
                continue
            if prev_at is not None and when is not None and when < prev_at:
                continue
            expected[code] = expected.get(code, Decimal("0")) + sign * filled
            evidence.setdefault(code, []).append(
                {
                    "order_id": order.get("order_id"),
                    "side": side,
                    "filled_qty": float(filled),
                    "updated_at": _iso(when),
                }
            )
        for code, exp in expected.items():
            if exp == 0:
                continue
            observed = cur_by_code.get(code, Decimal("0")) - prev_by_code.get(
                code, Decimal("0")
            )
            if abs(exp - observed) > ORDER_QTY_EPSILON:
                findings.append(
                    _finding(
                        "order_position_mismatch",
                        "warning",
                        {
                            "code": code,
                            "expected_delta": float(exp),
                            "observed_delta": float(observed),
                            "orders": evidence.get(code, []),
                            "tolerance": {"qty_epsilon": float(ORDER_QTY_EPSILON)},
                        },
                    )
                )
    return findings


# --- sync ------------------------------------------------------------------


def _markets_for(account: dict[str, Any]) -> list[str]:
    markets = [str(m).upper() for m in account.get("markets") or []]
    trade = [m for m in markets if m in _TRADE_MARKETS and not m.endswith(_FUND_SUFFIX)]
    return trade or markets[:1] or ["US"]


def _error(acc: dict[str, Any] | None, scope: str, exc: Exception) -> dict[str, Any]:
    return {
        "acc_id": acc["acc_id"] if acc else None,
        "trd_env": acc["trd_env"] if acc else None,
        "scope": scope,
        "code": getattr(exc, "code", type(exc).__name__),
        "message": str(exc),
    }


async def _sync_account(
    adapter: Any,
    db: Any,
    run_id: int,
    acc: dict[str, Any],
    seen_at: datetime,
    history_days: int,
    errors: list[dict[str, Any]],
    tolerances: dict[str, Decimal],
    counts: dict[str, int],
) -> dict[str, Any]:
    acc_id, trd_env = acc["acc_id"], acc["trd_env"]
    markets = _markets_for(acc)
    error_start = len(errors)

    funds_raw: dict[str, Any] | None = None
    for market in markets:
        try:
            row = await asyncio.to_thread(
                adapter.account_info,
                acc_id,
                trd_env,
                market,
                refresh_cache=True,
            )
        except Exception as exc:  # noqa: BLE001 - classified into run errors
            errors.append(_error(acc, f"account_info:{market}", exc))
            continue
        if row:
            funds_raw = row
            break
        errors.append(
            _error(
                acc,
                f"account_info:{market}",
                RuntimeError("OpenD returned no funds row"),
            )
        )
    if funds_raw is None:
        return {
            "acc_id": acc_id,
            "trd_env": trd_env,
            "status": "failed",
            "markets": markets,
        }

    start = (seen_at - timedelta(days=history_days)).strftime("%Y-%m-%d")
    end = seen_at.strftime("%Y-%m-%d")
    positions_by_code: dict[str, dict[str, Any]] = {}
    today_orders: dict[str, dict[str, Any]] = {}
    history_orders: dict[str, dict[str, Any]] = {}
    for market in markets:
        calls = (
            (
                "positions",
                lambda m=market: adapter.positions(
                    acc_id, trd_env, m, refresh_cache=True
                ),
            ),
            (
                "orders",
                lambda m=market: adapter.orders(acc_id, trd_env, m, refresh_cache=True),
            ),
            (
                "order_history",
                lambda m=market: adapter.order_history(
                    acc_id, trd_env, m, start=start, end=end
                ),
            ),
        )
        for scope, call in calls:
            try:
                rows = await asyncio.to_thread(call)
            except Exception as exc:  # noqa: BLE001 - classified into run errors
                errors.append(_error(acc, f"{scope}:{market}", exc))
                continue
            for row in rows or []:
                if scope == "positions":
                    code = row.get("code")
                    if code:
                        positions_by_code[str(code)] = row
                else:
                    order_id = row.get("order_id")
                    if order_id is None or str(order_id) == "":
                        continue
                    target = today_orders if scope == "orders" else history_orders
                    target[str(order_id)] = row

    merged_orders = {**history_orders, **today_orders}
    funds = normalize_funds(funds_raw)
    positions = [normalize_position(row, seen_at) for row in positions_by_code.values()]
    orders = [
        normalize_order(acc_id, trd_env, row, seen_at) for row in merged_orders.values()
    ]

    previous = await db.latest_snapshot(acc_id, trd_env)
    previous_positions = (
        await db.list_snapshot_positions(previous["snapshot_id"])
        if previous is not None
        else []
    )
    findings = reconcile_account(
        acc_id,
        trd_env,
        funds,
        positions,
        orders,
        previous,
        previous_positions,
        tolerances=tolerances,
    )
    recorded = await db.record_account_sync(
        run_id=run_id,
        acc_id=acc_id,
        trd_env=trd_env,
        observed_at=seen_at,
        funds=funds,
        positions=positions,
        orders=orders,
        findings=findings,
    )
    counts["snapshots"] += 1
    counts["positions"] += recorded.get("positions", len(positions))
    counts["orders"] += recorded.get("orders", len(orders))
    counts["findings"] += recorded.get("findings", len(findings))
    return {
        "acc_id": acc_id,
        "trd_env": trd_env,
        "status": "partial" if len(errors) > error_start else "ok",
        "markets": markets,
        "snapshot_id": recorded.get("snapshot_id"),
        "positions": len(positions),
        "orders": len(orders),
        "findings": len(findings),
    }


async def sync_ledger(
    adapter: Any | None = None,
    *,
    now: datetime | None = None,
    db_module: Any | None = None,
    history_days: int = DEFAULT_HISTORY_DAYS,
) -> dict[str, Any]:
    """Run one sync pass over every account OpenD exposes and return its result."""
    if adapter is None:
        from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig

        adapter = FutuOpenD(OpenDConfig.from_env())
    db = db_module or _db()
    started_at = now or datetime.now(UTC)
    observed_at = started_at
    run_id = await db.start_sync_run(started_at)
    errors: list[dict[str, Any]] = []
    accounts_summary: list[dict[str, Any]] = []
    counts = {
        "accounts": 0,
        "snapshots": 0,
        "positions": 0,
        "orders": 0,
        "findings": 0,
    }
    tolerances = recon_tolerances()
    try:
        raw_accounts = await asyncio.to_thread(adapter.list_accounts)
    except Exception as exc:  # noqa: BLE001 - recorded on the run
        errors.append(_error(None, "accounts", exc))
        await db.finish_sync_run(
            run_id,
            finished_at=datetime.now(UTC),
            status="failed",
            accounts=[],
            counts=counts,
            errors=errors,
        )
        return {
            "run_id": run_id,
            "status": "failed",
            "counts": counts,
            "errors": errors,
            "accounts": [],
        }

    accounts = [normalize_account(row) for row in raw_accounts or []]
    counts["accounts"] = len(accounts)
    await db.upsert_accounts(accounts, seen_at=observed_at)
    for acc in accounts:
        summary = await _sync_account(
            adapter,
            db,
            run_id,
            acc,
            observed_at,
            history_days,
            errors,
            tolerances,
            counts,
        )
        accounts_summary.append(summary)
    if not errors:
        status = "succeeded"
    elif counts["snapshots"]:
        status = "partial"
    else:
        status = "failed"
    await db.finish_sync_run(
        run_id,
        finished_at=datetime.now(UTC),
        status=status,
        accounts=accounts_summary,
        counts=counts,
        errors=errors,
    )
    return {
        "run_id": run_id,
        "status": status,
        "counts": counts,
        "errors": errors,
        "accounts": accounts_summary,
    }


# --- reads (API and scripts go through these) ------------------------------


async def list_accounts(db_module: Any | None = None) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_accounts()


async def latest_snapshot(
    acc_id: int, trd_env: str | None = None, db_module: Any | None = None
) -> dict[str, Any] | None:
    return await (db_module or _db()).latest_snapshot(acc_id, trd_env)


async def latest_positions(
    acc_id: int, trd_env: str | None = None, db_module: Any | None = None
) -> tuple[int | None, list[dict[str, Any]]]:
    db = db_module or _db()
    snapshot = await db.latest_snapshot(acc_id, trd_env)
    if snapshot is None:
        return None, []
    return snapshot["snapshot_id"], await db.list_snapshot_positions(
        snapshot["snapshot_id"]
    )


async def list_orders(
    acc_id: int,
    trd_env: str | None = None,
    limit: int = 200,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_orders(acc_id, trd_env, limit)


async def list_sync_runs(
    limit: int = 20, db_module: Any | None = None
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_sync_runs(limit)


async def list_findings(
    *,
    run_id: int | None = None,
    acc_id: int | None = None,
    trd_env: str | None = None,
    kind: str | None = None,
    severity: str | None = None,
    limit: int = 100,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_findings(
        run_id=run_id,
        acc_id=acc_id,
        trd_env=trd_env,
        kind=kind,
        severity=severity,
        limit=limit,
    )

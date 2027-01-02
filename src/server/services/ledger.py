"""Account ledger: sync one OpenD snapshot per owner/account, then reconcile.

The sync reads accounts from the local Futu OpenD adapter (including REAL and
SIMULATE; it filters none), fetches funds, positions, today's orders and a
recent order-history window per account, upserts the ledger tables and writes
one snapshot bundle. A failed scope is recorded in the run's ``errors`` and
does not abort the other accounts or scopes.

Reconciliation only records findings; it never changes or blocks an order.
Whether a check alerts at all, and with which thresholds, comes from the owner's
active private assets (scope ``{"ledger": "recon"}``, structured fields below),
read through ``private_assets.active_policies``. No threshold is hardcoded here:
when a policy value is absent that check does not run.

- ``snapshot_abs_tolerance`` + ``snapshot_rel_tolerance``: positions market value
  vs snapshot market value, and cash + market value vs total assets
- ``cash_swing_abs``: absolute cash change since the previous snapshot
- ``order_qty_epsilon``: filled-order delta vs observed position change

The values applied are recorded in each finding's ``detail.tolerance``.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from market_protocol.symbology import market_home

# Which private-asset scope and structured fields configure ledger reconciliation.
RECON_POLICY_SCOPE = {"ledger": "recon"}
RECON_POLICY_KEYS = (
    "snapshot_abs_tolerance",
    "snapshot_rel_tolerance",
    "cash_swing_abs",
    "order_qty_epsilon",
)
# Operational fetch window for history_order_list_query; not a judgment threshold.
DEFAULT_HISTORY_DAYS = 30

logger = logging.getLogger(__name__)


class LedgerError(Exception):
    """A refused ledger operation; ``code`` picks the HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class LedgerForbidden(LedgerError):
    def __init__(self, message: str = "Account belongs to another owner"):
        super().__init__("forbidden", message)


class SyncInProgress(LedgerError):
    def __init__(self, owner_id: str):
        super().__init__(
            "sync_in_progress", f"A ledger sync is already running for {owner_id}"
        )


class LedgerNotFound(LedgerError):
    def __init__(self, message: str):
        super().__init__("not_found", message)


def _db():
    from src.server.database import ledger as db

    return db


async def load_recon_policy(
    owner_id: str, *, as_of: datetime | None = None
) -> dict[str, Decimal]:
    """Thresholds from the owner's active private assets for ledger recon.

    Absent fields mean that check is not configured and does not run. Newer
    effective assets override older ones (``active_policies`` lists newest
    first). Malformed values are ignored rather than defaulted.
    """
    from src.server.services import policy_evaluator, private_assets

    assets = await private_assets.active_policies(
        owner_id, as_of=as_of, scope=RECON_POLICY_SCOPE
    )
    policy: dict[str, Decimal] = {}
    used = set()
    for asset in reversed(assets):
        structured = asset.get("structured")
        if not isinstance(structured, dict):
            structured = (asset.get("version") or {}).get("structured") or {}
        for key in RECON_POLICY_KEYS:
            value = structured.get(key)
            if value is None:
                continue
            try:
                parsed = Decimal(str(value))
            except InvalidOperation:
                continue
            if parsed.is_finite():
                policy[key] = parsed
                await policy_evaluator.record_asset_use(
                    owner_id, asset, "ledger:recon", used
                )
    return policy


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


def exchange_zone(market: str):
    home = market_home(market.lower())
    return ZoneInfo(home[1]) if home else UTC


def order_market(row, fallback=""):
    parts = str(row.get("code") or "").upper().split(".")
    return next(
        (part for part in (parts[0], parts[-1]) if part in ("US", "HK")),
        str(row.get("market") or fallback),
    )


def _dt(value: Any, market: str = "") -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if not parsed.tzinfo:
        parsed = parsed.replace(tzinfo=exchange_zone(market))
    return parsed.astimezone(UTC)


def receipt_time(row, market=""):
    return _dt(
        row.get("updated_time") or row.get("update_time"), order_market(row, market)
    )


def merge_receipts(rows, market=""):
    """Status is terminal once confirmed. Average price belongs to the largest cumulative fill."""

    def rank(row):
        status = row.get("order_status")
        terminal = status in (
            "FILLED_ALL",
            "CANCELLED_PART",
            "CANCELLED_ALL",
            "DELETED",
            "DISABLED",
            "FAILED",
            "TIMEOUT",
        )
        at = receipt_time(row, market) or _dt(
            row.get("create_time"), order_market(row, market)
        )
        return (
            terminal,
            at or datetime.min.replace(tzinfo=UTC),
            _dec(row.get("dealt_qty")) or 0,
            status == "FILLED_ALL",
        )

    latest = max(rows, key=rank)
    fill = max(
        rows,
        key=lambda row: (
            _dec(row.get("dealt_qty")) or 0,
            bool(row.get("dealt_avg_price")),
            rank(row),
        ),
    )
    merged = dict(latest)
    if fill is not latest:
        if (_dec(fill.get("dealt_qty")) or 0) > (_dec(latest.get("dealt_qty")) or 0):
            merged.pop("dealt_avg_price", None)
        for key in (
            "dealt_qty",
            "dealt_avg_price",
            "fee_amount",
            "total_fee",
            "dealt_fee",
            "fees",
            "fee",
        ):
            if key in fill:
                merged[key] = fill[key]
        if receipt_time(fill, market):
            merged["fill_time"] = receipt_time(fill, market).isoformat()
    return merged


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
    acc_id: int, trd_env: str, row: dict[str, Any], seen_at: datetime, market: str = ""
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
        "created_at": _dt(row.get("create_time"), order_market(row, market)),
        "updated_at": receipt_time(row, market),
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
    previous_filled: dict[str, Decimal] | None = None,
    tolerances: dict[str, Decimal] | None = None,
) -> list[dict[str, Any]]:
    """Findings for one account snapshot. Pure; never raises on missing fields.

    A threshold that is absent from ``tolerances`` turns its check off.
    """
    tol = tolerances or {}
    abs_tol = _dec(tol.get("snapshot_abs_tolerance"))
    rel_tol = _dec(tol.get("snapshot_rel_tolerance"))
    cash_swing = _dec(tol.get("cash_swing_abs"))
    qty_epsilon = _dec(tol.get("order_qty_epsilon"))
    findings: list[dict[str, Any]] = []

    cash = _dec(funds.get("cash"))
    reported_mv = _dec(funds.get("market_val"))
    total_assets = _dec(funds.get("total_assets"))

    # 1. Same-snapshot consistency (only where the owner configured tolerances).
    position_currencies = sorted(
        {str(c) for p in positions if (c := p.get("currency"))}
    )
    snapshot_currency = funds.get("currency")
    cross_currency = len(position_currencies) > 1 or bool(snapshot_currency) and any(
        c != snapshot_currency for c in position_currencies
    )
    coverage = (funds.get("raw") or {}).get("market_coverage", {})
    failed_markets = {
        market
        for market, scopes in coverage.items()
        if scopes.get("positions") == "failed"
    }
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
    elif (
        not failed_markets
        and abs_tol is not None
        and rel_tol is not None
        and reported_mv is not None
    ):
        positions_mv = sum(
            (_dec(p.get("market_val")) or Decimal("0") for p in positions),
            Decimal("0"),
        )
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
                        "tolerance": {
                            "abs": float(abs_tol),
                            "rel": float(rel_tol),
                            "limit": float(limit),
                        },
                    },
                )
            )
    if (
        abs_tol is not None
        and rel_tol is not None
        and cash is not None
        and reported_mv is not None
        and total_assets is not None
    ):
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
                        "tolerance": {
                            "abs": float(abs_tol),
                            "rel": float(rel_tol),
                            "limit": float(limit),
                        },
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
        if cash_swing is not None and prev_cash is not None and cash is not None:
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
                            "tolerance": float(cash_swing),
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

        # 3. Incremental filled orders since the previous sync vs observed
        # position change. Order timestamps are exchange-local and are not used:
        # the delta is the growth of stored filled_qty per order.
        if qty_epsilon is not None:
            stored_fills = previous_filled or {}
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
                if (
                    not code
                    or NO_MARKET_FILTER in failed_markets
                    or order_market(order) in failed_markets
                ):
                    continue
                order_id = str(order.get("order_id") or "")
                prev_filled = _dec(stored_fills.get(order_id)) or Decimal("0")
                delta_filled = filled - prev_filled
                if delta_filled <= 0:
                    continue
                expected[code] = expected.get(code, Decimal("0")) + sign * delta_filled
                evidence.setdefault(code, []).append(
                    {
                        "order_id": order_id,
                        "side": side,
                        "filled_qty": float(filled),
                        "previous_filled_qty": float(prev_filled),
                        "filled_qty_delta": float(delta_filled),
                    }
                )
            for code, exp in expected.items():
                if exp == 0:
                    continue
                observed = cur_by_code.get(code, Decimal("0")) - prev_by_code.get(
                    code, Decimal("0")
                )
                if abs(exp - observed) > qty_epsilon:
                    findings.append(
                        _finding(
                            "order_position_mismatch",
                            "warning",
                            {
                                "code": code,
                                "expected_delta": float(exp),
                                "observed_delta": float(observed),
                                "orders": evidence.get(code, []),
                                "tolerance": {"qty_epsilon": float(qty_epsilon)},
                            },
                        )
                    )
    return findings


# --- sync ------------------------------------------------------------------


# Futu's TrdMarket.NONE: one trade context with no market filter.
NO_MARKET_FILTER = "N/A"


def _markets_for(account: dict[str, Any]) -> list[str]:
    """Markets OpenD reports as authorized; none means one unfiltered query."""
    markets = [str(m) for m in account.get("markets") or [] if str(m).strip()]
    return markets or [NO_MARKET_FILTER]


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
    owner_id: str,
    run_id: int,
    acc: dict[str, Any],
    seen_at: datetime,
    history_days: int,
    errors: list[dict[str, Any]],
    tolerances: dict[str, Decimal],
    counts: dict[str, int],
) -> dict[str, Any]:
    acc_id, trd_env = acc["acc_id"], acc["trd_env"]
    reported_markets = [str(m) for m in acc.get("markets") or [] if str(m).strip()]
    markets = _markets_for(acc)
    error_start = len(errors)

    funds_raw: dict[str, Any] | None = None
    for market in markets:
        info_scope = (
            "account_info" if market == NO_MARKET_FILTER else f"account_info:{market}"
        )
        try:
            row = await asyncio.to_thread(
                adapter.account_info,
                acc_id,
                trd_env,
                market,
                refresh_cache=True,
            )
        except Exception as exc:  # noqa: BLE001 - classified into run errors
            errors.append(_error(acc, info_scope, exc))
            continue
        if row:
            funds_raw = row
            break
        errors.append(
            _error(acc, info_scope, RuntimeError("OpenD returned no funds row"))
        )
    if funds_raw is None:
        return {
            "acc_id": acc_id,
            "trd_env": trd_env,
            "status": "failed",
            "markets": reported_markets,
        }

    positions_by_code: dict[str, dict[str, Any]] = {}
    receipts: dict[str, list] = {}
    venues = {}
    coverage = {market: {} for market in markets}
    for market in markets:
        today = seen_at.astimezone(exchange_zone(market)).date()
        start = (today - timedelta(days=history_days)).isoformat()
        end = today.isoformat()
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
                coverage[market][scope] = "ok"
            except Exception as exc:  # noqa: BLE001 - classified into run errors
                coverage[market][scope] = "failed"
                label = scope if market == NO_MARKET_FILTER else f"{scope}:{market}"
                errors.append(_error(acc, label, exc))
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
                    receipts.setdefault(str(order_id), []).append(row)
                    venues[str(order_id)] = market

    funds = normalize_funds(funds_raw)
    funds["raw"] = {**funds_raw, "market_coverage": coverage}
    positions = [normalize_position(row, seen_at) for row in positions_by_code.values()]
    orders = [
        normalize_order(
            acc_id, trd_env, merge_receipts(rows, venues[key]), seen_at, venues[key]
        )
        for key, rows in receipts.items()
    ]

    previous = await db.latest_snapshot(owner_id, acc_id, trd_env)
    previous_positions = (
        await db.list_snapshot_positions(owner_id, previous["snapshot_id"])
        if previous is not None
        else []
    )
    failed = {m for m in markets if coverage[m]["positions"] == "failed"}
    if failed:
        positions.extend(
            {k: v for k, v in p.items() if k not in ("position_id", "snapshot_id")}
            for p in previous_positions
            if p["code"] not in positions_by_code
            and (NO_MARKET_FILTER in failed or order_market(p, markets[0]) in failed)
        )
    previous_filled = (
        await db.previous_order_fills(owner_id, acc_id, trd_env)
        if previous is not None
        else {}
    )
    findings = reconcile_account(
        acc_id,
        trd_env,
        funds,
        positions,
        orders,
        previous,
        previous_positions,
        previous_filled=previous_filled,
        tolerances=tolerances,
    )
    recorded = await db.record_account_sync(
        owner_id=owner_id,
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
        "markets": reported_markets,
        "market_coverage": coverage,
        "snapshot_id": recorded.get("snapshot_id"),
        "positions": len(positions),
        "orders": len(orders),
        "findings": len(findings),
    }


async def sync_ledger(
    owner_id: str,
    adapter: Any | None = None,
    *,
    now: datetime | None = None,
    db_module: Any | None = None,
    history_days: int = DEFAULT_HISTORY_DAYS,
    policy: dict[str, Decimal] | None = None,
) -> dict[str, Any]:
    """Run one sync pass for ``owner_id`` and return its result.

    One pass per owner at a time (session advisory lock). A concurrent caller
    gets ``SyncInProgress``. A run whose process died while ``running`` is
    marked failed before the next pass starts. An unexpected exception marks
    the run failed with the error before propagating.
    """
    if adapter is None:
        from mcp_servers.futu_opend.adapter import FutuOpenD, OpenDConfig

        adapter = FutuOpenD(OpenDConfig.from_env())
    db = db_module or _db()
    started_at = now or datetime.now(UTC)
    observed_at = started_at
    async with db.sync_lock(owner_id) as acquired:
        if not acquired:
            raise SyncInProgress(owner_id)
        await db.recover_orphaned_runs(owner_id, at=started_at)
        run_id = await db.start_sync_run(owner_id, started_at)
        errors: list[dict[str, Any]] = []
        accounts_summary: list[dict[str, Any]] = []
        counts = {
            "accounts": 0,
            "snapshots": 0,
            "positions": 0,
            "orders": 0,
            "findings": 0,
        }
        try:
            tolerances = (
                policy
                if policy is not None
                else await load_recon_policy(owner_id, as_of=started_at)
            )
            try:
                raw_accounts = await asyncio.to_thread(adapter.list_accounts)
            except Exception as exc:  # noqa: BLE001 - recorded on the run
                errors.append(_error(None, "accounts", exc))
                await db.finish_sync_run(
                    owner_id,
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
            await db.upsert_accounts(owner_id, accounts, seen_at=observed_at)
            for acc in accounts:
                summary = await _sync_account(
                    adapter,
                    db,
                    owner_id,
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
                owner_id,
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
        except Exception as exc:  # noqa: BLE001 - recorded on the run then raised
            errors.append(_error(None, "sync", exc))
            try:
                await db.finish_sync_run(
                    owner_id,
                    run_id,
                    finished_at=datetime.now(UTC),
                    status="failed",
                    accounts=accounts_summary,
                    counts=counts,
                    errors=errors,
                )
            except Exception:  # noqa: BLE001 - keep the original exception
                logger.exception("Could not mark ledger sync run %s failed", run_id)
            raise


# --- reads (API and scripts go through these) ------------------------------


async def _guard_account(
    db: Any, owner_id: str, acc_id: int, trd_env: str | None
) -> None:
    if await db.account_belongs_to_other_owner(owner_id, acc_id, trd_env):
        raise LedgerForbidden()


async def list_accounts(
    owner_id: str, db_module: Any | None = None
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_accounts(owner_id)


async def latest_snapshot(
    owner_id: str,
    acc_id: int,
    trd_env: str | None = None,
    db_module: Any | None = None,
) -> dict[str, Any] | None:
    db = db_module or _db()
    row = await db.latest_snapshot(owner_id, acc_id, trd_env)
    if row is None:
        await _guard_account(db, owner_id, acc_id, trd_env)
    return row


async def latest_positions(
    owner_id: str,
    acc_id: int,
    trd_env: str | None = None,
    db_module: Any | None = None,
) -> tuple[int | None, list[dict[str, Any]]]:
    db = db_module or _db()
    snapshot = await latest_snapshot(owner_id, acc_id, trd_env, db_module=db)
    if snapshot is None:
        return None, []
    return snapshot["snapshot_id"], await db.list_snapshot_positions(
        owner_id, snapshot["snapshot_id"]
    )


async def equity_series(
    owner_id: str,
    acc_id: int,
    trd_env: str | None = None,
    *,
    limit: int | None = None,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    """Recorded account equity points (oldest first), for drawdown limits."""
    db = db_module or _db()
    return await db.snapshot_equity_series(owner_id, acc_id, trd_env, limit=limit)


async def list_orders(
    owner_id: str,
    acc_id: int,
    trd_env: str | None = None,
    limit: int = 200,
    db_module: Any | None = None,
) -> list[dict[str, Any]]:
    db = db_module or _db()
    await _guard_account(db, owner_id, acc_id, trd_env)
    return await db.list_orders(owner_id, acc_id, trd_env, limit)


async def list_sync_runs(
    owner_id: str, limit: int = 20, db_module: Any | None = None
) -> list[dict[str, Any]]:
    return await (db_module or _db()).list_sync_runs(owner_id, limit)


async def list_findings(
    owner_id: str,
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
        owner_id,
        run_id=run_id,
        acc_id=acc_id,
        trd_env=trd_env,
        kind=kind,
        severity=severity,
        limit=limit,
    )

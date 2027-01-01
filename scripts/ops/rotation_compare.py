#!/usr/bin/env python3
"""Compare a stored rotation run: execute the rotation vs hold unchanged.

Reads one ``rotation_run`` for ``--owner-id`` / ``--run-id``, fetches real
Futu OpenD daily bars for the first session open after the stored decision (t0) and ``--end-date`` (t1), and prints the end values of
portfolio A (execute enter/exit, hold the rest) and B (hold the initial
holdings untouched), their net P&L, the difference and whether the rotation
is a negative contribution.

Fees default to the Futu stock schedule in ``packs.finance.validation.fees``
(both sides); pass ``--cost-bps`` for a flat per-side bps model instead.

Usage:
    uv run python scripts/ops/rotation_compare.py --owner-id <user_id> \\
        --run-id <rotation_run uuid> --end-date 2026-12-30 \\
        --start-holdings '{"HK.00700": 100}' --cash-start 5000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo
from market_protocol.symbology import market_home
from market_protocol.calendars import get_calendar
from pathlib import Path
from typing import Any

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mcp_servers.futu_opend.adapter import (  # noqa: E402
    FutuAdapterError,
    FutuOpenD,
    OpenDConfig,
)
from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402
from scripts.ops.aodink_market import fetch_daily_bars  # noqa: E402
from src.packs.finance.validation.fees import (  # noqa: E402
    DEFAULT_FEE_SCHEDULE,
    FeeMode,
    compute_fee,
)
from src.server.services.rotation import RotationError  # noqa: E402
from src.server.services.rotation_review import compare_rotation  # noqa: E402


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}; expected YYYY-MM-DD"
        ) from None


def _holdings(value: str) -> dict[str, float]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"--start-holdings is not valid JSON: {exc}")
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError(
            '--start-holdings must be a JSON object like {"HK.00700": 100}'
        )
    return parsed


def _budget(value: str) -> float | dict[str, float]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        try:
            parsed = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(
                "--budget must be a number or a JSON object {code: weight}"
            ) from None
    if isinstance(parsed, bool) or not isinstance(parsed, (int, float, dict)):
        raise argparse.ArgumentTypeError(
            "--budget must be a number or a JSON object {code: weight}"
        )
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare a stored rotation run against holding unchanged."
    )
    parser.add_argument(
        "--owner-id", required=True, help="owner user id (explicit for operators)"
    )
    parser.add_argument("--run-id", required=True, help="rotation_run uuid")
    parser.add_argument(
        "--end-date", required=True, type=_iso_date, help="t1 date YYYY-MM-DD"
    )
    parser.add_argument(
        "--start-date",
        type=_iso_date,
        help="explicit fill date YYYY-MM-DD (required for legacy runs lacking a decision time)",
    )
    parser.add_argument(
        "--start-holdings",
        type=_holdings,
        default={},
        help="t0 holdings as JSON, e.g. '{\"HK.00700\": 100}' (default: none)",
    )
    parser.add_argument(
        "--cash-start", type=float, default=0.0, help="t0 cash (default: 0)"
    )
    parser.add_argument(
        "--budget",
        type=_budget,
        default=None,
        help="per-enter cash number, or {code: weight} JSON; default splits cash equally",
    )
    parser.add_argument(
        "--cost-bps",
        type=float,
        default=None,
        help="flat per-side fee in bps (default: Futu stock fee schedule)",
    )
    parser.add_argument(
        "--price-source", choices=("futu",), default="futu", help="price source"
    )
    parser.add_argument("--dsn", help="database URI (default: from DB_*)")
    return parser


def _market(code: str) -> str:
    head, _, tail = code.partition(".")
    for part in (head, tail):
        if part.upper() in ("HK", "US"):
            return part.upper()
    raise ValueError(
        f"no Futu fee schedule for code {code!r} (need HK./US. prefix or suffix); "
        "pass --cost-bps to use a flat rate"
    )


def _futu_fee(code: str, side: str, price: float, qty: float) -> float:
    return float(
        compute_fee(
            DEFAULT_FEE_SCHEDULE,
            market=_market(code),
            instrument="stock",
            side=side,
            price=price,
            quantity=qty,
            mode=FeeMode.ESTIMATED,
        ).total
    )


def _closes(bars: Sequence[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for bar in bars:
        day = str(bar.get("date") or str(bar.get("time_key") or "")[:10])
        close = bar.get("close")
        if day and isinstance(close, (int, float)) and not isinstance(close, bool):
            if math.isfinite(close):
                out[day] = float(close)
    return out


async def run(
    args: argparse.Namespace, adapter: Any | None = None, run_row: dict | None = None
) -> int:
    if run_row is None:
        from src.server.database import pool as db_pool
        from src.server.services import rotation as rotation_service

        app_pool = db_pool.get_or_create_pool()
        await app_pool.open()
        try:
            run_row = await rotation_service.get_run(args.owner_id, args.run_id)
        finally:
            await app_pool.close()
    if run_row.get("status") != "done":
        print(
            f"warning: run status is {run_row.get('status')!r}; comparing its items anyway",
            file=sys.stderr,
        )
    cfg = run_row.get("config") or {}
    stamp = cfg.get("decision_time")
    if not stamp and not args.start_date:
        raise ValueError("legacy run missing decision time; provide --start-date")
    at = datetime.fromisoformat(stamp) if stamp else None
    if at and at.utcoffset() is None:
        raise ValueError("decision time requires timezone")
    start = args.start_date or at.date()
    end = args.end_date
    if start > end:
        raise ValueError(f"--start-date {start} is after --end-date {end}")
    items = list(run_row.get("items") or [])
    actions = [
        {"code": item["code"], "action": item["action"]}
        for item in items
        if item.get("action") in ("enter", "hold", "exit")
    ]
    codes = list(dict.fromkeys([*args.start_holdings, *(a["code"] for a in actions)]))
    if not codes:
        raise ValueError("run has no holdings or enter/hold/exit actions to compare")
    markets = {_market(code) for code in codes}
    if len(markets) != 1:
        raise ValueError("mixed currencies not comparable without FX")
    market = markets.pop()
    calendar_id, zone = market_home(market.lower())
    calendar = get_calendar(calendar_id)
    if at and not args.start_date:
        start = at.astimezone(ZoneInfo(zone)).date()
        while (
            start <= end
            and (calendar.session_open_ms(start) or 0) <= at.timestamp() * 1000
        ):
            start += timedelta(days=1)
    opened = calendar.session_open_ms(start)
    if start > end or opened is None or (at and opened <= at.timestamp() * 1000):
        raise ValueError("no eligible open after decision in requested period")
    print(
        f"决策时间 {stamp or '未知'}，模拟成交时间 {datetime.fromtimestamp(opened / 1000, UTC).isoformat()}"
    )
    api = adapter or FutuOpenD(OpenDConfig.from_env())
    bars = await asyncio.to_thread(
        fetch_daily_bars,
        codes,
        None,
        api,
        start=start,
        end=end,
        as_of=datetime.now(UTC),
    )
    prices_start: dict[str, float] = {}
    prices_end: dict[str, float] = {}
    for code, rows in bars.items():
        closes = _closes(rows)
        for row in rows:
            if (
                str(row.get("date") or row.get("time_key"))[:10] == start.isoformat()
                and row.get("open") is not None
            ):
                prices_start[code] = row["open"]
        if end.isoformat() in closes:
            prices_end[code] = closes[end.isoformat()]
    observations = cfg.get("observations", {})
    lots = {
        code: observations[code]["lot_size"]
        for code in codes
        if observations.get(code, {}).get("lot_size")
    }
    multipliers = {
        code: observations[code]["multiplier"]
        for code in codes
        if observations.get(code, {}).get("multiplier")
    }
    if args.cost_bps is None and any(v != 1 for v in multipliers.values()):
        raise ValueError(
            "stock fee schedule cannot estimate contract costs; supply --cost-bps"
        )
    result = compare_rotation(
        args.start_holdings,
        actions,
        prices_start,
        prices_end,
        args.cash_start,
        budget=args.budget,
        lot_sizes=lots,
        multipliers=multipliers,
        cost_bps=0.0 if args.cost_bps is None else args.cost_bps,
        fee_fn=None if args.cost_bps is not None else _futu_fee,
    )
    _print_result(result, start, end, args.cost_bps)
    return 0


def _print_result(
    result: dict[str, Any], start: date, end: date, cost_bps: float | None
) -> None:
    fee_label = (
        "富途正股费率表（双向估算）" if cost_bps is None else f"{cost_bps} bps/边"
    )
    label = "净收益" if result["return_basis"] == "net" else "毛收益"
    print(f"区间: t0={start} t1={end}  费用: {fee_label}")
    print(
        f"期初净值: {result['initial_equity']:.2f}（现金 {result['cash_start']:.2f}）"
    )
    print(
        f"A 执行调仓: 期末净值 {result['end_value_a']:.2f} "
        f"{label} {result['pnl_a']:+.2f} 费用 {result['costs_a']:.2f}"
    )
    print(
        f"B 持有不动: 期末净值 {result['end_value_b']:.2f} {label} {result['pnl_b']:+.2f}"
    )
    print(f"差额 (A-B): {result['diff']:+.2f}")
    if result["negative_contribution"]:
        print(f"负贡献: 是 — {result['negative_contribution_reason']}")
    else:
        print("负贡献: 否")
    if result["trades"]:
        print("交易明细:")
        for trade in result["trades"]:
            print(
                f"  {trade['side']:<4} {trade['code']:<12} qty={trade['qty']:g} "
                f"price={trade['price']:g} gross={trade['gross']:.2f} "
                f"fee={trade['fee']:.2f} cash_after={trade['cash_after']:.2f}"
            )
    for skip in result["skipped"]:
        print(f"跳过 {skip['action']} {skip['code']}: {skip['reason']}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        point_app_pool_at(args.dsn or build_db_uri())
        return asyncio.run(run(args))
    except (RotationError, FutuAdapterError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

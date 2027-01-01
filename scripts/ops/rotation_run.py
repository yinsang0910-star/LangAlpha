#!/usr/bin/env python3
"""Run one rotation on real Futu OpenD data and store it.

Fetches daily QFQ bars (through the local history cache) and current
snapshots for ``--symbols``, scores them with ``src.server.services.rotation``
(using ``--config``, else the owner's active rotation policy asset), stores
one ``rotation_run`` and prints the top ranks and actions. Read-only against
market data and the broker: no order is ever placed. ``--owner-id`` is
explicit for operators.

Usage:
    uv run python scripts/ops/rotation_run.py --owner-id <user_id> \\
        --symbols HK.00700,US.AAPL --as-of 2026-12-30
    uv run python scripts/ops/rotation_run.py --owner-id <user_id> \\
        --symbols HK.00700,US.AAPL --as-of 2026-12-30 \\
        --current HK.00700 --days 120 --config rotation_config.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mcp_servers.futu_opend.adapter import (  # noqa: E402
    FutuAdapterError,
    OpenDConfig,
)
from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402
from scripts.ops.aodink_market import ScreeningOpenD, fetch_daily_bars, fetch_snapshots  # noqa: E402
from src.server.services.rotation import RotationError  # noqa: E402

TOP_RANKED = 10


def _codes(value: str) -> list[str]:
    parts = [p.strip().upper() for p in value.replace(" ", ",").split(",") if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError(
            "expected at least one code, e.g. HK.00700,US.AAPL"
        )
    return list(dict.fromkeys(parts))


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}; expected YYYY-MM-DD"
        ) from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one rotation from real Futu OpenD bars and snapshots."
    )
    parser.add_argument(
        "--owner-id", required=True, help="owner user id (explicit for operators)"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--screens", help="JSON by market: account_id, filter_list, plate_code, num"
    )
    source.add_argument(
        "--symbols",
        type=_codes,
        help="comma-separated Futu codes, e.g. HK.00700,US.AAPL",
    )
    parser.add_argument(
        "--as-of",
        required=True,
        type=_iso_date,
        help="as_of date YYYY-MM-DD; requires snapshots captured on the decision date",
    )
    parser.add_argument(
        "--days",
        type=int,
        help="calendar days of daily bars (default: derive from configured factor windows)",
    )
    parser.add_argument(
        "--current",
        type=_codes,
        default=[],
        help="currently held codes, comma-separated (default: none)",
    )
    parser.add_argument(
        "--config",
        help="rotation config JSON file (default: owner's active rotation policy)",
    )
    parser.add_argument(
        "--trigger", default="script", help="trigger label stored with the run"
    )
    parser.add_argument("--dsn", help="database URI (default: from DB_*)")
    return parser


def _load_config(path: str) -> dict[str, Any]:
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read --config {path!r}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"--config {path!r} is not valid JSON: {exc}") from None
    if not isinstance(config, dict):
        raise ValueError("--config must hold a JSON object")
    return config


def _print_run(run: dict[str, Any]) -> None:
    print(
        f"run id={run.get('id')} status={run.get('status')} "
        f"universe={run.get('universe_count')} ranked={run.get('ranked_count')}"
    )
    if run.get("error"):
        print(f"error: {run['error']}")
    items = list(run.get("items") or [])
    ranked = [item for item in items if item.get("rank") is not None]
    skipped = [item for item in items if item.get("rank") is None]
    shown = ranked[:TOP_RANKED] + [
        item for item in ranked[TOP_RANKED:] if item.get("action") != "watch"
    ]
    print(f"{'rank':>4} {'code':<12} {'score':>8} {'action':<6} reason")
    for item in shown:
        score = item.get("score")
        score_text = "-" if score is None else f"{score:.4f}"
        print(
            f"{item.get('rank'):>4} {item['code']:<12} {score_text:>8} "
            f"{item['action']:<6} {item.get('reason', '')}"
        )
    for item in skipped:
        print(
            f"{'-':>4} {item['code']:<12} {'-':>8} "
            f"{item['action']:<6} {item.get('reason', '')}"
        )
    counts = Counter(item["action"] for item in items)
    print(
        "actions: "
        + " ".join(
            f"{name}={counts.get(name, 0)}"
            for name in ("enter", "hold", "exit", "watch")
        )
    )


async def run(args: argparse.Namespace, adapter: Any | None = None) -> int:
    from src.server.database import pool as db_pool
    from src.server.services import rotation as service

    if args.as_of != date.today():
        raise ValueError(
            f"{args.as_of}: historical snapshot unavailable, not comparable with current quotes"
        )
    config = _load_config(args.config) if args.config else None
    api = adapter or ScreeningOpenD(OpenDConfig.from_env())
    if getattr(args, "screens", None):
        from src.server.services.market_universe import discover

        screens = _load_config(args.screens)
        held = set(args.current)
        for market, screen in screens.items():
            if market not in ("HK", "US"):
                raise ValueError("unsupported market")
            if "account_id" in screen:
                positions = await asyncio.to_thread(
                    api.positions, screen["account_id"], "SIMULATE", market
                )
                held.update(
                    p["code"]
                    for p in positions
                    if float(p["qty"]) and p["code"].startswith(market + ".")
                )
        args.current = sorted(held)
        args.symbols, snapshots, errors = await asyncio.to_thread(
            discover, api, screens, held
        )
        for market, error in errors.items():
            print(f"{market}: {error}", file=sys.stderr)
        if not snapshots or held.difference(args.symbols):
            raise ValueError("missing candidate or held snapshots")
    else:
        snapshots = await asyncio.to_thread(fetch_snapshots, args.symbols, api)
    at = datetime.now(UTC)
    app_pool = db_pool.get_or_create_pool()
    await app_pool.open()
    try:
        cfg = (
            service.validate_config(config)
            if config is not None
            else await service.load_rotation_config(args.owner_id, as_of=at)
        )
        if args.days is not None:
            start = args.as_of - timedelta(days=args.days)
        else:
            start = args.as_of
            window = max(factor["window"] for factor in cfg["factors"].values())
            for market in cfg["universe"]["markets"]:
                calendar, day = service.latest_closed(market, at)
                for _ in range(window):
                    day = calendar.previous_session(day)
                start = min(start, day)
        bars = await asyncio.to_thread(
            fetch_daily_bars,
            args.symbols,
            None,
            api,
            start=start,
            end=args.as_of,
            as_of=at,
        )
        row = await service.run_rotation(
            args.owner_id,
            args.current,
            snapshots,
            bars,
            at,
            config=cfg,
            trigger=args.trigger,
        )
    finally:
        await app_pool.close()
    _print_run(row)
    return 0 if row.get("status") == "done" else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.days is not None and args.days < 1:
        parser.error("--days must be at least 1")
    try:
        point_app_pool_at(args.dsn or build_db_uri())
        return asyncio.run(run(args))
    except (RotationError, FutuAdapterError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

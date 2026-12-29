#!/usr/bin/env python3
"""Run one strategy trial on real Futu OpenD daily bars and store the run.

Loads the trial by ``--trial-id`` (scoped to ``--owner-id``), fetches K_DAY/QFQ
bars for each of its symbols over the trial's date range through the local
history cache, runs the backtest and five-layer gates via
``src.server.services.strategy_trials.run_trial`` and prints the verdict and
per-layer results. No order is placed; ``--owner-id`` is explicit for
operators.

Usage:
    uv run python scripts/ops/trial_run.py --owner-id <user_id> --trial-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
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
from src.server.services.strategy_trials import TrialError  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one strategy trial from real Futu OpenD daily bars."
    )
    parser.add_argument(
        "--owner-id", required=True, help="owner user id (explicit for operators)"
    )
    parser.add_argument("--trial-id", required=True, help="strategy trial id (UUID)")
    parser.add_argument("--dsn", help="database URI (default: from DB_*)")
    return parser


def _print_run(run: dict[str, Any]) -> None:
    print(
        f"run id={run.get('id')} trial={run.get('trial_id')} "
        f"run_no={run.get('run_no')} status={run.get('status')}"
    )
    if run.get("error"):
        print(f"error: {run['error']}")
    metrics = run.get("metrics") or {}
    if metrics:
        print(
            "metrics: "
            f"n_trades={metrics.get('n_trades', 0)} "
            f"total_return={metrics.get('total_return', 0.0):.4f} "
            f"max_drawdown={metrics.get('max_drawdown', 0.0):.4f} "
            f"win_rate={metrics.get('win_rate', 0.0):.4f}"
        )
    verdict = run.get("verdict") or {}
    if verdict:
        print(
            f"verdict: overall={verdict.get('overall')} "
            f"passed={verdict.get('passed')} "
            f"insufficient_layers={verdict.get('insufficient_layers', [])}"
        )
        for reason in verdict.get("reasons") or []:
            print(f"  reason: {reason}")
    layers = run.get("layers") or {}
    for name in ("L0", "L1", "L2", "L3", "L4"):
        layer = layers.get(name)
        if not isinstance(layer, dict):
            continue
        gaps = sorted((layer.get("gaps") or {}).keys())
        reasons = layer.get("reasons") or []
        print(
            f"{name}: status={layer.get('status')} passed={layer.get('passed')} "
            f"gaps={gaps} reasons={len(reasons)}"
        )


async def run(args: argparse.Namespace, adapter: Any | None = None) -> int:
    from src.server.database import pool as db_pool
    from src.server.services import strategy_trials as service

    api = adapter or FutuOpenD(OpenDConfig.from_env())

    def bars_provider(symbol: str, start: str, end: str) -> list[dict[str, Any]]:
        bars = fetch_daily_bars([symbol], None, api, start=start, end=end)
        return bars.get(str(symbol).strip().upper(), [])

    app_pool = db_pool.get_or_create_pool()
    await app_pool.open()
    try:
        row = await service.run_trial(
            args.owner_id, args.trial_id, bars_provider=bars_provider
        )
    finally:
        await app_pool.close()
    _print_run(row)
    return 0 if row.get("status") == "completed" else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        point_app_pool_at(args.dsn or build_db_uri())
        return asyncio.run(run(args))
    except (TrialError, FutuAdapterError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Autopilot scheduler entry point: one cycle, a loop, or an owner decision.

Reads the owner's active autopilot config asset(s) (scope ``{"autopilot":
"config"}``; one or more, run one cycle each per round), fetches real daily
bars and snapshots from the local Futu OpenD (``FUTU_OPEND_HOST``, default
127.0.0.1), runs ``src.server.services.autopilot.sync_cycle`` and prints the
run, order states and skipped intents. Orders are only sent when the policy
assets allow them and ``--dry-run`` is not set; ``trd_env`` and ``order_type``
come from the config. Only verified simulation accounts can receive orders.

Every live (non ``--dry-run``) ``--once``/``--loop`` round first reconciles
all non-terminal orders of the owner against broker order history
(``reconcile_open_orders``), whatever account or market the current config now
uses; only fills/terminal states are applied, no new order is placed. An
invalid active config is skipped with its reason while valid ones still run.

Usage:
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --once
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --loop --interval 300
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --once --dry-run
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --approve <order_id>
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --reject <order_id>
    uv run python scripts/ops/aodink_autopilot.py --owner-id <user_id> --reconcile <order_id>

Authorization / 授权口径: constraints live only in the owner's private assets;
policy_evaluator is allow-by-default (no matching asset -> allow), so to ask
for per-order confirmation add a global ``require_approval`` policy asset
(empty scope) and higher-priority scoped ``allow``/``deny`` assets on top.
Autopilot evaluates with action ``order.place`` and context keys ``account``
and ``tool=place_order``.

The process shares one pool and reports failures separately for each config.

Windows scheduling / Windows 任务计划程序与开机自启:
1. Task Scheduler (任务计划程序) preferred for ``--once``: create task
   "AodinkAutopilot", trigger "Daily" -> repeat every 5 minutes (or "At
   startup"), action "Start a program":
     Program:   C:\\path\\to\\repo\\.venv\\Scripts\\python.exe
     Arguments: scripts\\ops\\aodink_autopilot.py --owner-id <user_id> --once --trigger scheduled
     Start in:  C:\\path\\to\\repo
   Put DB_* and FUTU_OPEND_HOST in a wrapper .cmd (``set DB_HOST=... && python ...``) or in the
   task's user environment; do not paste secrets into the task arguments.
   Enable "Run task as soon as possible after a scheduled start is missed" and
   "If the task fails, restart every 1 minute" in the task settings.
2. Startup / 常驻: either a Task Scheduler task triggered "At startup" that
   runs ``--loop --interval 300`` with "If the task fails, restart every 1
   minute" and "Stop the task if it runs longer than: disabled", or NSSM
   (``nssm install AodinkAutopilot ...``) as a Windows service. A shortcut to
   a ``start_autopilot.cmd`` in ``shell:startup`` (Win+R -> shell:startup)
   also works for a logged-in desktop session.
3. Choose one: ``--once`` lets Task Scheduler own the cadence (failures show
   in task history); ``--loop`` owns the cadence and logs to its stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mcp_servers.futu_opend.adapter import (  # noqa: E402
    FutuAdapterError,
    FutuOpenD,
    is_option,
    OpenDConfig,
)
from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402
from scripts.ops.aodink_market import ScreeningOpenD, fetch_daily_bars, fetch_snapshots  # noqa: E402
from src.server.services.allocation import AllocationError  # noqa: E402
from src.server.services.autopilot import AutopilotError  # noqa: E402
from src.server.services.rotation import RotationError  # noqa: E402


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError("--interval must be at least 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the trading autopilot (rotation -> allocation -> policy -> orders)."
    )
    parser.add_argument(
        "--owner-id", required=True, help="owner user id (explicit for operators)"
    )
    parser.add_argument(
        "--trigger", choices=("cli", "scheduled", "manual"), default="cli"
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--once", action="store_true", help="run one cycle and exit")
    action.add_argument(
        "--loop", action="store_true", help="run cycles forever, one every --interval"
    )
    action.add_argument("--approve", metavar="ORDER_ID", help="approve and submit an order")
    action.add_argument("--reject", metavar="ORDER_ID", help="reject an awaiting order")
    action.add_argument(
        "--reconcile",
        metavar="ORDER_ID",
        help="resolve an outcome_unknown order against recent broker orders",
    )
    parser.add_argument(
        "--interval",
        type=_positive_int,
        default=300,
        help="seconds between cycles with --loop (default: 300)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compute intents and policies but never call place_order",
    )
    parser.add_argument("--dsn", help="database URI (default: from DB_*)")
    return parser


def _print_result(result: dict[str, Any]) -> None:
    run = result.get("run") or {}
    summary = result.get("summary") or {}
    print(
        f"run id={run.get('id')} status={run.get('status')} "
        f"skipped={summary.get('skipped', False)}"
    )
    if run.get("error"):
        print(f"error: {run['error']}")
    if summary.get("skipped"):
        print(f"skipped: {summary.get('reason', '')}")
    if summary.get("rotation_run_id"):
        print(f"rotation run: {summary['rotation_run_id']}")
    allocation = summary.get("allocation")
    if isinstance(allocation, dict):
        print(
            f"allocation: total_capital={allocation.get('total_capital')} "
            f"per_position_budget={allocation.get('per_position_budget')}"
        )
    for order in result.get("orders") or []:
        print(
            f"order id={order.get('id')} {order.get('side')} {order.get('symbol')} "
            f"qty={order.get('qty')} state={order.get('state')}"
            + (f" futu_order_id={order['futu_order_id']}" if order.get("futu_order_id") else "")
            + (f" error={order['error']}" if order.get("error") else "")
        )
    risk = summary.get("risk")
    if isinstance(risk, dict):
        notes = "; ".join(str(note) for note in risk.get("notes") or [])
        print(f"risk status={risk.get('status')}" + (f" notes: {notes}" if notes else ""))
    for item in summary.get("skipped_intents") or []:
        print(f"skipped {item.get('action')} {item.get('symbol')}: {item.get('reason')}")


def _print_order(order: dict[str, Any]) -> None:
    print(
        f"order id={order.get('id')} state={order.get('state')} "
        f"{order.get('side')} {order.get('symbol')} qty={order.get('qty')}"
        + (f" futu_order_id={order['futu_order_id']}" if order.get("futu_order_id") else "")
        + (f" error={order['error']}" if order.get("error") else "")
    )


async def _with_pool(call: Any) -> Any:
    from src.server.database import pool as db_pool

    # One process opens the shared pool once and reuses it across the
    # reconcile / load-configs / per-config cycle calls; closing it after the
    # first call leaves the cached pool unusable (psycopg PoolClosed).
    app_pool = db_pool.get_or_create_pool()
    if app_pool.closed:
        await app_pool.open()
    return await call()


async def _run_cycle(
    owner_id: str,
    *,
    place: bool,
    trigger: str = "cli",
    reconciliation=None,
    adapter: Any | None = None,
    config: dict[str, Any] | None = None,
    history_cache: dict[tuple[str, str, str], list[Any]] | None = None,
) -> dict[str, Any]:
    from src.server.services import autopilot as service, ledger

    async def call() -> dict[str, Any]:
        cfg = config if config is not None else await service.load_config(owner_id)
        now = datetime.now(UTC)
        if not cfg["enabled"]:
            return await service.sync_cycle(
                owner_id,
                snapshots=[],
                bars_by_code={},
                as_of=now,
                config=cfg,
                place=place,
                trigger=trigger,
                reconciliation=reconciliation,
            )
        api = adapter or FutuOpenD(OpenDConfig.from_env())
        symbols = list(cfg["symbols"])
        zone = ledger.exchange_zone(ledger.order_market({"code": symbols[0]}))
        as_of = now.astimezone(zone).date()
        account_data: dict[str, Any] = {}
        if place:
            account_id = int(cfg["account_id"])
            markets = dict.fromkeys(
                ledger.order_market({"code": code}, code.split(".", 1)[0].upper())
                for code in symbols
            )
            if isinstance(cfg.get("universe"), dict):
                markets.update(dict.fromkeys(cfg["universe"]))
            order_history = getattr(api, "order_history", None)
            lookback = (
                as_of - timedelta(days=service.RECONCILE_LOOKBACK_DAYS)
            ).isoformat()
            broker_rows: list[Any] = []
            position_rows: list[Any] = []
            for market in markets:
                # A scheduled round already reconciled every open order, including other accounts.
                if reconciliation is None:
                    broker_rows.extend(
                        await asyncio.to_thread(
                            api.orders,
                            account_id,
                            cfg["trd_env"],
                            market,
                            refresh_cache=True,
                        )
                    )
                    # order_list_query only covers the current trading day; after
                    # a day roll a recently submitted order must be read from
                    # order history so its terminal state can be applied.
                    if callable(order_history):
                        key = (str(account_id), str(cfg["trd_env"]), str(market))
                        rows = (
                            history_cache.get(key)
                            if history_cache is not None
                            else None
                        )
                        if rows is None:
                            fetched = await asyncio.to_thread(
                                order_history,
                                account_id,
                                cfg["trd_env"],
                                market,
                                start=lookback,
                                end=as_of.isoformat(),
                            )
                            rows = (
                                [row for row in fetched if isinstance(row, Mapping)]
                                if isinstance(fetched, (list, tuple))
                                else []
                            )
                            if history_cache is not None and isinstance(
                                fetched, (list, tuple)
                            ):
                                history_cache[key] = rows
                        broker_rows.extend(rows)
                position_rows.extend(
                    await asyncio.to_thread(
                        api.positions,
                        account_id,
                        cfg["trd_env"],
                        market,
                        refresh_cache=True,
                    )
                )
            account_data = {"positions": position_rows}
            if reconciliation is None:
                account_data["broker_orders"] = broker_rows
        held = []
        if place:
            for row in position_rows:
                if isinstance(row, dict) and (
                    code := str(row.get("code") or "").strip().upper()
                ):
                    held.append(code)
        if cfg.get("universe"):
            if not place:
                held = list(cfg.get("holdings") or {})
            screen = ScreeningOpenD(api.config) if type(api) is FutuOpenD else api
            symbols, errors = await service.cycle_symbols(cfg, screen, held)
            account_data["universe_errors"] = errors
            if symbols:
                cfg = dict(cfg, symbols=symbols)
        else:
            symbols = list(dict.fromkeys([*symbols, *held]))
        # The common stock projection drops broker contract sizes.
        options = any(is_option(code) for code in symbols)
        snapshots = []
        # OpenD accepts at most 400 codes per snapshot request.
        for i in range(0, len(symbols), 400):
            batch = symbols[i:i+400]
            if not options:
                snapshots.extend(await asyncio.to_thread(fetch_snapshots, batch, api))
                continue
            raw = await asyncio.to_thread(api.market_snapshot, batch)
            received = datetime.now(UTC)
            for row in raw:
                if not row.get("code"):
                    continue
                market = ledger.order_market(row)
                stamp = row.get("as_of") or row.get("update_time")
                observed = ledger._dt(stamp, market) if stamp else received
                snapshots.append(
                    {
                        **row,
                        "market": market,
                        "as_of": observed.isoformat() if observed else None,
                    }
                )
        decision_at = datetime.now(zone)
        bars = await asyncio.to_thread(
            fetch_daily_bars, symbols, cfg["days"], api, as_of=decision_at
        ) if symbols else {}
        return await service.sync_cycle(
            owner_id,
            snapshots=snapshots,
            bars_by_code=bars,
            as_of=decision_at,
            config=cfg,
            place=place,
            trigger=trigger,
            reconciliation=reconciliation,
            adapter=api,
            **account_data,
        )

    return await _with_pool(call)


async def _reconcile_open_orders(
    owner_id: str,
    *,
    adapter: Any | None = None,
    history_cache: dict[tuple[str, str, str], list[Any]] | None = None,
    configs=None,
    summary=None,
) -> list[dict[str, Any]]:
    from src.server.services import autopilot as service

    api = adapter or FutuOpenD(OpenDConfig.from_env())
    return await _with_pool(
        lambda: service.reconcile_open_orders(
            owner_id,
            adapter=api,
            history_cache=history_cache,
            configs=configs,
            summary=summary,
        )
    )


async def _load_configs(owner_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    from src.server.services import autopilot as service

    return await _with_pool(lambda: service.load_configs(owner_id))


async def _run_cycles(
    owner_id: str, *, place: bool, adapter: Any | None = None, trigger: str = "cli"
) -> list[dict[str, Any]]:
    """Reconcile open orders (live rounds only), then one cycle per valid config."""
    api = adapter or FutuOpenD(OpenDConfig.from_env())
    history_cache: dict[tuple[str, str, str], list[Any]] = {}
    try:
        configs, errors = await _load_configs(owner_id)
    except AutopilotError:
        if place:
            await _reconcile_open_orders(owner_id, adapter=api, configs=[])
        raise
    summary = []
    if place:
        try:
            await _reconcile_open_orders(
                owner_id,
                adapter=api,
                history_cache=history_cache,
                configs=configs,
                summary=summary,
            )
        except Exception as exc:  # reconciliation must never block the cycles
            summary = None
            print(
                f"reconcile failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )
    for error in errors:
        print(f"skipped invalid config: {error}", file=sys.stderr, flush=True)
    results: list[dict[str, Any]] = []
    for cfg in configs:
        try:
            result = await _run_cycle(
                owner_id,
                place=place,
                adapter=api,
                config=cfg,
                trigger=trigger,
                reconciliation=None
                if summary is None
                else [
                    r
                    for r in summary
                    if r.get("account_id") == cfg["account_id"]
                    and r.get("trd_env") == cfg.get("trd_env")
                ],
                history_cache=history_cache,
            )
        except Exception as exc:  # one failing config must not stop the others
            error = f"{type(exc).__name__}: {exc}"
            print(f"cycle failed: {error}", file=sys.stderr, flush=True)
            result = {"run": {"status": "failed", "error": error}, "summary": {}}
        _print_result(result)
        results.append(result)
    return results


async def _approve(owner_id: str, order_id: str, *, adapter: Any | None = None) -> dict[str, Any]:
    from src.server.services import autopilot as service

    return await _with_pool(
        lambda: service.approve_order(order_id, owner_id, adapter=adapter)
    )


async def _reject(owner_id: str, order_id: str) -> dict[str, Any]:
    from src.server.services import autopilot as service

    return await _with_pool(lambda: service.reject_order(order_id, owner_id))


async def _reconcile(
    owner_id: str, order_id: str, *, adapter: Any | None = None
) -> dict[str, Any]:
    from src.server.services import autopilot as service

    return await _with_pool(
        lambda: service.reconcile_order(order_id, owner_id, adapter=adapter)
    )


async def run(args: argparse.Namespace, adapter: Any | None = None) -> int:
    if args.approve:
        _print_order(await _approve(args.owner_id, args.approve, adapter=adapter))
        return 0
    if args.reject:
        _print_order(await _reject(args.owner_id, args.reject))
        return 0
    if args.reconcile:
        _print_order(
            await _reconcile(args.owner_id, args.reconcile, adapter=adapter)
        )
        return 0
    place = not args.dry_run
    if args.once:
        results = await _run_cycles(
            args.owner_id, place=place, adapter=adapter, trigger=args.trigger
        )
        done = bool(results) and all(
            (result.get("run") or {}).get("status") == "done" for result in results
        )
        return 0 if done else 1
    while True:
        try:
            await _run_cycles(
                args.owner_id, place=place, adapter=adapter, trigger=args.trigger
            )
        except Exception as exc:  # one bad cycle must not stop the loop
            print(
                f"cycle failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )
        await asyncio.sleep(args.interval)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.dry_run and (args.approve or args.reject or args.reconcile):
        parser.error(
            "--dry-run cannot be combined with --approve, --reject or --reconcile"
        )
    try:
        point_app_pool_at(args.dsn or build_db_uri())
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0
    except (
        AutopilotError,
        RotationError,
        AllocationError,
        FutuAdapterError,
    FutuOpenD,
        ValueError,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

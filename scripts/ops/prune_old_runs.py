#!/usr/bin/env python3
"""Prune stale detail rows from old rotation and autopilot runs.

Run rows, their key summary and the order ledger (``autopilot_order``) stay
untouched; only the bulky detail is cleared once it falls outside the window:

- ``rotation_run_item`` rows belonging to rotation runs older than the window;
- the ``skipped_intents`` / ``reconciliation`` arrays inside
  ``autopilot_run.summary`` of runs older than the window (replaced by their
  counts under ``summary.pruned``).

Retention days come from ``--days`` or, when omitted, the owner's active
private asset with scope ``{"ops": "retention"}`` and structured
``{"run_detail_days": N}`` (``N`` a positive integer). With neither, nothing
is deleted: the script only prints the row counts. ``--dry-run`` always only
reports. Safe to run repeatedly.

    python scripts/ops/prune_old_runs.py --owner-id local-dev-user --days 90
    python scripts/ops/prune_old_runs.py --owner-id local-dev-user --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Run as a script, sys.path[0] is scripts/ops, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Json  # noqa: E402

from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402
from src.server.database.pool import get_db_connection  # noqa: E402

RETENTION_SCOPE = {"ops": "retention"}
RETENTION_FIELD = "run_detail_days"
#: The bulky arrays of ``autopilot_run.summary`` older runs drop.
SUMMARY_DETAIL_KEYS = ("skipped_intents", "reconciliation")

_OWNERS_SQL = (
    "SELECT owner_id FROM rotation_run UNION SELECT owner_id FROM autopilot_run "
    "ORDER BY owner_id"
)
_TOTALS_SQL = """
    SELECT
      (SELECT count(*) FROM rotation_run WHERE owner_id = %s) AS rotation_runs,
      (SELECT count(*) FROM rotation_run_item i
         JOIN rotation_run r ON r.id = i.run_id
        WHERE r.owner_id = %s) AS rotation_run_items,
      (SELECT count(*) FROM autopilot_run WHERE owner_id = %s) AS autopilot_runs
"""
_ROTATION_CANDIDATES_SQL = """
    SELECT count(*) AS n
      FROM rotation_run_item i
      JOIN rotation_run r ON r.id = i.run_id
     WHERE r.owner_id = %s AND r.created_at < %s
"""
_AUTOPILOT_CANDIDATES_SQL = """
    SELECT id::text AS id, summary
      FROM autopilot_run
     WHERE owner_id = %s AND started_at < %s
       AND (summary ?| ARRAY['skipped_intents', 'reconciliation'])
"""
_DELETE_ROTATION_ITEMS_SQL = """
    DELETE FROM rotation_run_item i
     USING rotation_run r
     WHERE i.run_id = r.id AND r.owner_id = %s AND r.created_at < %s
"""
_UPDATE_RUN_SUMMARY_SQL = (
    "UPDATE autopilot_run SET summary = %s::jsonb WHERE owner_id = %s AND id = %s"
)


def positive_days(value: Any) -> int | None:
    """``value`` as a positive integer number of days, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            return None
    if not isinstance(value, int) or value < 1:
        return None
    return value


def retention_days_from_assets(assets: Any) -> tuple[int | None, Mapping[str, Any] | None]:
    """The retention window from an owner's active retention assets, if any."""
    for asset in assets or ():
        if not isinstance(asset, Mapping):
            continue
        structured = asset.get("structured")
        if not isinstance(structured, Mapping):
            structured = (asset.get("version") or {}).get("structured")
        if isinstance(structured, Mapping):
            days = positive_days(structured.get(RETENTION_FIELD))
            if days is not None:
                return days, asset
    return None, None


def prune_summary(summary: Any) -> tuple[Any, bool]:
    """``summary`` without its bulky detail arrays, recording their counts.

    A summary with no such arrays is returned unchanged, which makes a second
    pass over the same row a no-op.
    """
    if not isinstance(summary, Mapping):
        return summary, False
    dropped = {
        key: len(value)
        for key, value in summary.items()
        if key in SUMMARY_DETAIL_KEYS and isinstance(value, list)
    }
    if not dropped:
        return dict(summary), False
    out = {key: value for key, value in summary.items() if key not in dropped}
    counts = out.get("pruned")
    counts = dict(counts) if isinstance(counts, Mapping) else {}
    for key, count in dropped.items():
        counts.setdefault(f"{key}_count", count)
    out["pruned"] = counts
    return out, True


def _days_arg(text: str) -> int:
    days = positive_days(text)
    if days is None:
        raise argparse.ArgumentTypeError("--days must be an integer >= 1")
    return days


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--dsn", help="Postgres URI; defaults to DB_*")
    parser.add_argument(
        "--owner-id",
        help="Owner whose runs are pruned; default: every owner with runs",
    )
    parser.add_argument(
        "--days",
        type=_days_arg,
        help="Retention window in days (default: the owner's ops:retention asset)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be pruned without changing anything",
    )
    return parser


async def _owners(cur: Any, owner_id: str | None) -> list[str]:
    if owner_id:
        return [owner_id]
    await cur.execute(_OWNERS_SQL)
    return [row["owner_id"] for row in await cur.fetchall()]


async def _window_for(
    owner_id: str, days: int | None
) -> tuple[int | None, str | None]:
    if days is not None:
        return days, "days"
    from src.server.services import policy_evaluator, private_assets

    assets = await private_assets.active_policies(owner_id, scope=RETENTION_SCOPE)
    configured, asset = retention_days_from_assets(assets)
    if configured is not None and asset is not None:
        await policy_evaluator.record_asset_use(owner_id, asset, "ops:retention", set())
    return configured, "private_asset" if configured is not None else None


async def prune(args: argparse.Namespace, *, now: datetime | None = None) -> dict[str, Any]:
    """Report (and unless a dry run or no window) prune one owner or all."""
    today = now or datetime.now(UTC)
    report: dict[str, Any] = {
        "now": today.isoformat(),
        "dry_run": bool(args.dry_run),
        "owners": [],
    }
    async with get_db_connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            owners = await _owners(cur, args.owner_id)
        for owner_id in owners:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(_TOTALS_SQL, (owner_id, owner_id, owner_id))
                totals = dict(await cur.fetchone() or {})
                days, source = await _window_for(owner_id, args.days)
                entry: dict[str, Any] = {
                    "owner_id": owner_id,
                    "days": days,
                    "source": source,
                    "totals": totals,
                    "eligible": {"rotation_run_items": 0, "autopilot_runs": 0},
                    "deleted": {"rotation_run_items": 0, "autopilot_runs": 0},
                }
                report["owners"].append(entry)
                if days is None:
                    entry["cleanup"] = "not_configured"
                    continue
                cutoff = today - timedelta(days=days)
                await cur.execute(_ROTATION_CANDIDATES_SQL, (owner_id, cutoff))
                rotation_items = int((await cur.fetchone() or {}).get("n") or 0)
                await cur.execute(_AUTOPILOT_CANDIDATES_SQL, (owner_id, cutoff))
                summaries: list[tuple[str, dict[str, Any]]] = []
                for row in await cur.fetchall():
                    summary, changed = prune_summary(row["summary"])
                    if changed:
                        summaries.append((row["id"], summary))
                entry["eligible"] = {
                    "rotation_run_items": rotation_items,
                    "autopilot_runs": len(summaries),
                }
                if args.dry_run:
                    entry["cleanup"] = "dry_run"
                    continue
                async with conn.transaction():
                    async with conn.cursor(row_factory=dict_row) as write:
                        await write.execute(
                            _DELETE_ROTATION_ITEMS_SQL, (owner_id, cutoff)
                        )
                        deleted_items = max(write.rowcount, 0)
                        updated = 0
                        for run_id, summary in summaries:
                            await write.execute(
                                _UPDATE_RUN_SUMMARY_SQL,
                                (Json(summary), owner_id, run_id),
                            )
                            updated += max(write.rowcount, 0)
                entry["deleted"] = {
                    "rotation_run_items": deleted_items,
                    "autopilot_runs": updated,
                }
                entry["cleanup"] = "applied"
    return report


async def _run_with_pool(args: argparse.Namespace) -> int:
    from src.server.database import pool as db_pool

    pool = db_pool.get_or_create_pool()
    await pool.open()
    try:
        report = await prune(args)
    finally:
        await pool.close()
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    point_app_pool_at(args.dsn or build_db_uri())
    return asyncio.run(_run_with_pool(args))


if __name__ == "__main__":
    sys.exit(main())

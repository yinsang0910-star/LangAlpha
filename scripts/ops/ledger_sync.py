"""Run one broker-account ledger sync against the local Futu OpenD.

Reads OpenD through ``mcp_servers/futu_opend/adapter.py`` (host/port from
``FUTU_OPEND_HOST`` / ``FUTU_OPEND_PORT``), writes accounts, one snapshot per
account, positions, orders, the sync run and reconciliation findings, then
prints the run summary as JSON.

Usage (from the repo root, in a Python environment with the backend deps and
``futu-api``):
    uv run python scripts/ops/ledger_sync.py [--owner USER_ID]
    uv run python scripts/ops/ledger_sync.py --dsn postgresql://... --owner USER_ID

``--owner`` defaults to ``LEDGER_OWNER_ID``, then ``AUTH_USER_ID``, then
``local-dev-user`` (the server's local dev user). Connects with DB_* unless
--dsn is given. Read-only against OpenD; never places, modifies or cancels an
order.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ops._db import build_db_uri, point_app_pool_at  # noqa: E402


async def run(owner_id: str) -> int:
    from src.server.database import pool as db_pool
    from src.server.services import ledger

    pool = db_pool.get_or_create_pool()
    await pool.open()
    try:
        result = await ledger.sync_ledger(owner_id)
    except ledger.SyncInProgress as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        await pool.close()
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
    return 0 if result.get("status") in ("succeeded", "partial") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--dsn", help="Postgres URI; defaults to DB_*")
    parser.add_argument(
        "--owner",
        default=os.environ.get("LEDGER_OWNER_ID")
        or os.environ.get("AUTH_USER_ID")
        or "local-dev-user",
        help="Owner user id the rows belong to",
    )
    args = parser.parse_args()
    point_app_pool_at(args.dsn or build_db_uri())
    return asyncio.run(run(args.owner))


if __name__ == "__main__":
    sys.exit(main())

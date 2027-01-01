"""JSON: trial, grid (parameter to value list), optional config, bars by symbol, paper_account_id and rotation_id (prior ranked universe instead of trial.symbols)."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def run():
    from scripts.ops._db import build_db_uri, point_app_pool_at
    from src.server.database import pool
    from src.server.services.strategy_trials import run_sweep

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--dsn")
    args = parser.parse_args()
    options = json.loads(args.config.read_text(encoding="utf-8"))
    if "bars" in options:
        bars = options.pop("bars")
        options["bars_provider"] = lambda symbol, start, end: bars[symbol]
    point_app_pool_at(args.dsn or build_db_uri())
    db = pool.get_or_create_pool()
    await db.open()
    try:
        result = await run_sweep(args.owner_id, **options)
        print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
        return int(
            any(r["status"] != "completed" or "proposal_error" in r for r in result)
        )
    finally:
        await db.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))

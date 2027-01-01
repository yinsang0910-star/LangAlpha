"""JSON: account_id, market, day, thread_id, rotation_id, benchmark, comparison (compare_rotation options), thresholds (loss_return, negative_pnl, positive_pnl)."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def run():
    from scripts.ops._db import build_db_uri, point_app_pool_at
    from src.server.database import pool
    from src.server.services.daily_review import daily_review

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--dsn")
    args = parser.parse_args()
    options = json.loads(args.config.read_text(encoding="utf-8"))
    point_app_pool_at(args.dsn or build_db_uri())
    db = pool.get_or_create_pool()
    await db.open()
    try:
        result = await daily_review(args.owner_id, **options)
        print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
        return 0
    finally:
        await db.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))

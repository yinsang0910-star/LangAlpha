"""Old-Aodink importer against real PostgreSQL (private-asset tables, migrations 198/199).

Runs the real service path: create_proposal -> approve as owner, scope-based
idempotency, and the candidate -> approve upgrade without duplication.
Requires the integration DB (run with ``uv run pytest -m integration
tests/integration/test_import_old_private_data_db.py``).
"""

from __future__ import annotations

import json

import pytest

from scripts.ops import import_old_private_data as script
from src.server.services import private_assets as service

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("patched_get_db_connection", "cleanup_tables"),
]


def _write(path, rows):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


async def test_import_is_idempotent_and_approves_as_owner(tmp_path, seed_user):
    owner = seed_user["user_id"]
    _write(
        tmp_path / "trading_principles.jsonl",
        [
            {
                "principle_id": "p-int-1",
                "content": "单标的仓位不超过三成。",
                "enabled": 1,
                "kind": "clause",
                "created_at": "2026-11-28T07:41:54Z",
                "updated_at": "2026-11-28T07:41:54Z",
            }
        ],
    )
    _write(
        tmp_path / "trading_rule_thresholds.jsonl",
        [{"rule": "stop_loss", "value": "-0.20", "updated_at": "2026-11-25T01:03:27Z"}],
    )
    items = script.build_items(tmp_path)

    first = await script.import_items(owner, items)
    assert first["principle"]["create"] == 1
    assert first["parameter_threshold"]["create"] == 1

    active = await service.list_assets(owner, kinds=["principle"])
    assert len(active) == 1
    asset = active[0]
    assert asset["status"] == "active"
    assert asset["version"]["approved_by"] == owner
    assert asset["scope"]["source"] == "aodink"
    assert asset["scope"]["source_id"] == "p-int-1"
    assert asset["version"]["evidence"][0]["id"] == "p-int-1"

    # Re-running creates nothing and approves nothing.
    second = await script.import_items(owner, items)
    assert second["principle"] == {
        "create": 0,
        "candidate": 0,
        "approve": 0,
        "skip": 1,
        "failed": 0,
    }
    assert second["parameter_threshold"] == {
        "create": 0,
        "candidate": 0,
        "approve": 0,
        "skip": 1,
        "failed": 0,
    }
    assert await script._resolve_owner(owner) == owner
    with pytest.raises(SystemExit):
        await script._resolve_owner("")


async def test_candidate_then_approve_does_not_duplicate(tmp_path, seed_user):
    owner = seed_user["user_id"]
    _write(
        tmp_path / "trading_rule_thresholds.jsonl",
        [
            {
                "rule": "margin_buffer",
                "value": "0.20",
                "updated_at": "2026-11-25T01:03:27Z",
            }
        ],
    )
    items = script.build_items(tmp_path)

    cand = await script.import_items(owner, items, as_candidate=True)
    assert cand["parameter_threshold"]["create"] == 1
    assert await service.list_assets(owner, kinds=["parameter_threshold"]) == []

    upgraded = await script.import_items(owner, items, as_candidate=False)
    assert upgraded["parameter_threshold"] == {
        "create": 0,
        "candidate": 0,
        "approve": 1,
        "skip": 0,
        "failed": 0,
    }
    active = await service.list_assets(owner, kinds=["parameter_threshold"])
    assert len(active) == 1
    assert active[0]["version"]["approved_by"] == owner

    # Dry-run never writes and still reports skips for existing assets.
    dry = await script.import_items(owner, items, dry_run=True)
    assert dry["parameter_threshold"] == {
        "create": 0,
        "candidate": 0,
        "approve": 0,
        "skip": 1,
        "failed": 0,
    }

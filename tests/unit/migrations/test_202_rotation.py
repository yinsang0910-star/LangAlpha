"""202's rotation tables, pinned: tables, indexes, lock timeout, rollback."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_VERSIONS = Path(__file__).resolve().parents[3] / "migrations" / "versions"


def _flat(sql) -> str:
    return re.sub(r"\s+", " ", str(sql)).strip()


@pytest.fixture
def migration(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "migration_202", _VERSIONS / "202_rotation.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    events: list[str] = []
    op = MagicMock()
    op.execute.side_effect = lambda sql: events.append(_flat(sql))
    monkeypatch.setattr(module, "op", op)
    return module, events


def test_it_follows_201(migration):
    module, _events = migration
    assert (module.revision, module.down_revision) == ("202", "201")


def test_upgrade_creates_tables_indexes_and_bounds_its_lock(migration):
    module, events = migration
    module.upgrade()

    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    run = next(
        e for e in events if e.startswith("CREATE TABLE IF NOT EXISTS rotation_run (")
    )
    item = next(
        e
        for e in events
        if e.startswith("CREATE TABLE IF NOT EXISTS rotation_run_item (")
    )
    for part in (
        "id UUID PRIMARY KEY DEFAULT gen_random_uuid()",
        "owner_id VARCHAR(255) NOT NULL",
        "trigger TEXT NOT NULL",
        "config JSONB NOT NULL DEFAULT '{}'::jsonb",
        "universe_count INTEGER NOT NULL",
        "ranked_count INTEGER NOT NULL",
        "status TEXT NOT NULL CHECK (status IN ('done', 'failed'))",
        "error TEXT",
    ):
        assert part in run
    for part in (
        "run_id UUID NOT NULL REFERENCES rotation_run(id) ON DELETE CASCADE",
        "code TEXT NOT NULL",
        "rank INTEGER",
        "score DOUBLE PRECISION",
        "factors JSONB NOT NULL DEFAULT '{}'::jsonb",
        "action TEXT NOT NULL CHECK (action IN ( 'enter', 'hold', 'exit', 'watch' ))",
        "reason TEXT NOT NULL DEFAULT ''",
    ):
        assert part in item
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_rotation_run_owner ")
        and "(owner_id, created_at DESC)" in e
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_rotation_run_item_run ")
        and "(run_id, rank)" in e
        for e in events
    )


def test_downgrade_drops_both_tables(migration):
    module, events = migration
    module.downgrade()
    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    assert events[1:] == [
        "DROP TABLE IF EXISTS rotation_run_item",
        "DROP TABLE IF EXISTS rotation_run",
    ]

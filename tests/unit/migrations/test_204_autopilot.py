"""204's autopilot tables, pinned: columns, indexes, lock timeout, rollback."""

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
        "migration_204", _VERSIONS / "204_autopilot.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    events: list[str] = []
    op = MagicMock()
    op.execute.side_effect = lambda sql: events.append(_flat(sql))
    monkeypatch.setattr(module, "op", op)
    return module, events


def test_it_follows_203(migration):
    module, _events = migration
    assert (module.revision, module.down_revision) == ("204", "203")


def test_base_head_is_204_and_chain_is_static():
    from src.server.services.pack_migrations import BASE_HEAD

    assert BASE_HEAD == "204"
    source = (_VERSIONS / "204_autopilot.py").read_text(encoding="utf-8")
    assert 'revision = "204"' in source
    assert 'down_revision = "203"' in source
    prev = (_VERSIONS / "203_paper_trials.py").read_text(encoding="utf-8")
    assert 'revision = "203"' in prev
    assert 'down_revision = "202"' in prev


def test_upgrade_creates_tables_indexes_and_bounds_its_lock(migration):
    module, events = migration
    module.upgrade()

    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    run = next(
        e for e in events if e.startswith("CREATE TABLE IF NOT EXISTS autopilot_run (")
    )
    order = next(
        e
        for e in events
        if e.startswith("CREATE TABLE IF NOT EXISTS autopilot_order (")
    )
    for part in (
        "id UUID PRIMARY KEY DEFAULT gen_random_uuid()",
        "owner_id VARCHAR(255) NOT NULL",
        "trigger TEXT NOT NULL",
        "started_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        "finished_at TIMESTAMPTZ",
        "status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ( "
        "'running', 'done', 'failed' ))",
        "summary JSONB NOT NULL DEFAULT '{}'::jsonb",
        "error TEXT",
    ):
        assert part in run
    for part in (
        "id UUID PRIMARY KEY DEFAULT gen_random_uuid()",
        "owner_id VARCHAR(255) NOT NULL",
        "run_id UUID REFERENCES autopilot_run(id) ON DELETE SET NULL",
        "symbol TEXT NOT NULL",
        "market TEXT NOT NULL",
        "side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL'))",
        "qty NUMERIC(28, 6) NOT NULL CHECK (qty > 0)",
        "price NUMERIC(28, 6)",
        "order_type TEXT NOT NULL DEFAULT 'NORMAL'",
        "trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL'))",
        "account_id TEXT NOT NULL",
        "action TEXT NOT NULL CHECK (action IN ('enter', 'exit'))",
        "state TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN ( "
        "'proposed', 'awaiting_approval', 'approved', 'submitted', "
        "'deduped', 'outcome_unknown', 'failed', 'rejected', 'denied' ))",
        "policy_verdict JSONB NOT NULL DEFAULT '{}'::jsonb",
        "futu_order_id TEXT",
        "error TEXT",
        "idempotency_key TEXT NOT NULL UNIQUE",
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        "decided_at TIMESTAMPTZ",
        "submitted_at TIMESTAMPTZ",
    ):
        assert part in order
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_autopilot_order_owner_state ")
        and "(owner_id, state)" in e
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_autopilot_order_owner_created ")
        and "(owner_id, created_at DESC)" in e
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_autopilot_run_owner ")
        for e in events
    )
    assert any(
        e.startswith("CREATE UNIQUE INDEX IF NOT EXISTS uq_autopilot_order_open_side ")
        and "(owner_id, symbol, side)" in e
        and "WHERE state IN (" in e
        for e in events
    )


def test_downgrade_drops_both_tables(migration):
    module, events = migration
    module.downgrade()
    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    assert events[1:] == [
        "DROP TABLE IF EXISTS autopilot_order",
        "DROP TABLE IF EXISTS autopilot_run",
    ]

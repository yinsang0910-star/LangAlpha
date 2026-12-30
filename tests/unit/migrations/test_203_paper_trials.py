"""203's paper trial tables, pinned: columns, indexes, lock timeout, rollback."""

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
        "migration_203", _VERSIONS / "203_paper_trials.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    events: list[str] = []
    op = MagicMock()
    op.execute.side_effect = lambda sql: events.append(_flat(sql))
    monkeypatch.setattr(module, "op", op)
    return module, events


def test_it_follows_202(migration):
    module, _events = migration
    assert (module.revision, module.down_revision) == ("203", "202")


def test_upgrade_creates_tables_indexes_and_bounds_its_lock(migration):
    module, events = migration
    module.upgrade()

    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    trial = next(
        e for e in events if e.startswith("CREATE TABLE IF NOT EXISTS paper_trial (")
    )
    position = next(
        e
        for e in events
        if e.startswith("CREATE TABLE IF NOT EXISTS paper_position (")
    )
    trade = next(
        e for e in events if e.startswith("CREATE TABLE IF NOT EXISTS paper_trade (")
    )
    for part in (
        "id UUID PRIMARY KEY DEFAULT gen_random_uuid()",
        "owner_id VARCHAR(255) NOT NULL",
        "strategy_trial_id UUID REFERENCES strategy_trial(id) ON DELETE SET NULL",
        "name TEXT NOT NULL",
        "template TEXT NOT NULL",
        "params JSONB NOT NULL DEFAULT '{}'::jsonb",
        "symbols JSONB NOT NULL DEFAULT '[]'::jsonb",
        "account_id TEXT",
        "state TEXT NOT NULL DEFAULT 'running' CHECK (state IN ( "
        "'running', 'stopped', 'completed' ))",
        "started_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        "ended_at TIMESTAMPTZ",
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
    ):
        assert part in trial
    for part in (
        "paper_trial_id UUID NOT NULL REFERENCES paper_trial(id) ON DELETE CASCADE",
        "symbol TEXT NOT NULL",
        "market TEXT NOT NULL",
        "side TEXT NOT NULL CHECK (side IN ('long', 'short'))",
        "qty NUMERIC(28, 6) NOT NULL CHECK (qty > 0)",
        "entry_price NUMERIC(28, 6) NOT NULL CHECK (entry_price > 0)",
        "entry_time TIMESTAMPTZ NOT NULL",
        "stop_price NUMERIC(28, 6)",
        "new_risk NUMERIC(28, 8)",
        "status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed'))",
        "exit_price NUMERIC(28, 6)",
        "exit_time TIMESTAMPTZ",
        "fees NUMERIC(28, 6) NOT NULL DEFAULT 0",
        "net_return NUMERIC(28, 8)",
    ):
        assert part in position
    for part in (
        "paper_trial_id UUID NOT NULL REFERENCES paper_trial(id) ON DELETE CASCADE",
        "symbol TEXT NOT NULL",
        "market TEXT NOT NULL",
        "side TEXT NOT NULL CHECK (side IN ('long', 'short'))",
        "qty NUMERIC(28, 6) NOT NULL",
        "entry_price NUMERIC(28, 6) NOT NULL",
        "exit_price NUMERIC(28, 6) NOT NULL",
        "entry_time TIMESTAMPTZ NOT NULL",
        "exit_time TIMESTAMPTZ NOT NULL",
        "fees NUMERIC(28, 6) NOT NULL DEFAULT 0",
        "net_return NUMERIC(28, 8) NOT NULL",
        "holding_days NUMERIC(28, 4) NOT NULL DEFAULT 0",
        "note TEXT NOT NULL DEFAULT ''",
    ):
        assert part in trade
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_paper_trial_owner_state ")
        and "(owner_id, state)" in e
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_paper_position_trial_status ")
        and "(paper_trial_id, status)" in e
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_paper_trial_strategy_trial ")
        for e in events
    )
    assert any(
        e.startswith("CREATE INDEX IF NOT EXISTS idx_paper_trade_trial_exit ")
        for e in events
    )


def test_downgrade_drops_all_three_tables(migration):
    module, events = migration
    module.downgrade()
    assert events[0] == "SET LOCAL lock_timeout = '5s'"
    assert events[1:] == [
        "DROP TABLE IF EXISTS paper_trade",
        "DROP TABLE IF EXISTS paper_position",
        "DROP TABLE IF EXISTS paper_trial",
    ]

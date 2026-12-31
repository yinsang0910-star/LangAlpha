"""Static revision chain and SQL contract for the paper-skip marker."""

from importlib import import_module
from unittest.mock import Mock

from src.server.services.pack_migrations import BASE_HEAD


def test_207_follows_206_and_adds_paper_skipped_at(monkeypatch):
    migration = import_module("migrations.versions.207_autopilot_paper_skip")
    assert (BASE_HEAD, migration.revision, migration.down_revision) == (
        "207",
        "207",
        "206",
    )
    op = Mock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()
    sql = op.execute.call_args.args[0]
    assert "ADD COLUMN IF NOT EXISTS paper_skipped_at TIMESTAMPTZ" in sql

    op.reset_mock()
    migration.downgrade()
    rollback = op.execute.call_args.args[0]
    assert "DROP COLUMN IF EXISTS paper_skipped_at" in rollback

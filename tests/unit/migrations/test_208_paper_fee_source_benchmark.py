"""Static revision chain and SQL contract for fee source and trial benchmark."""

from importlib import import_module
from unittest.mock import Mock

from src.server.services.pack_migrations import BASE_HEAD


def test_208_follows_207_and_adds_fee_source_and_benchmark(monkeypatch):
    migration = import_module("migrations.versions.208_paper_fee_source_benchmark")
    assert (BASE_HEAD, migration.revision, migration.down_revision) == (
        "208",
        "208",
        "207",
    )
    op = Mock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()
    sql = "\n".join(call.args[0] for call in op.execute.call_args_list)
    assert "ADD COLUMN IF NOT EXISTS fee_source TEXT" in sql
    assert "ALTER TABLE paper_position" in sql
    assert "ALTER TABLE paper_trade" in sql
    assert "ALTER TABLE strategy_trial" in sql
    assert "ADD COLUMN IF NOT EXISTS benchmark TEXT" in sql

    op.reset_mock()
    migration.downgrade()
    rollback = "\n".join(call.args[0] for call in op.execute.call_args_list)
    assert "DROP COLUMN IF EXISTS fee_source" in rollback
    assert "DROP COLUMN IF EXISTS benchmark" in rollback

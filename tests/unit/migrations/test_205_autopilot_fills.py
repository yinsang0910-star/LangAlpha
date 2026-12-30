"""Static revision chain and SQL contract for autopilot broker fills."""

from importlib import import_module
from unittest.mock import Mock

from src.server.services.pack_migrations import BASE_HEAD


def test_205_follows_204_and_extends_the_order_check(monkeypatch):
    migration = import_module("migrations.versions.205_autopilot_fills")
    assert (BASE_HEAD, migration.revision, migration.down_revision) == (
        "205",
        "205",
        "204",
    )
    op = Mock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()
    sql = op.execute.call_args.args[0]
    assert "ADD COLUMN IF NOT EXISTS dealt_qty NUMERIC NOT NULL DEFAULT 0" in sql
    assert "DROP CONSTRAINT IF EXISTS autopilot_order_state_check" in sql
    assert "ADD CONSTRAINT autopilot_order_state_check" in sql
    assert "'filled', 'cancelled'" in sql
    assert "'deduped', 'outcome_unknown'" in sql

    op.reset_mock()
    migration.downgrade()
    update, rollback = [c.args[0] for c in op.execute.call_args_list[-2:]]
    assert "state IN ('filled', 'cancelled') THEN 'failed'" in update
    assert "DROP COLUMN dealt_qty" in rollback
    assert "'filled'" not in rollback and "'cancelled'" not in rollback
    assert "'deduped', 'outcome_unknown'" in rollback

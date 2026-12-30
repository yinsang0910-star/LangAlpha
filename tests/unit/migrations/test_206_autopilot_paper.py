"""Static revision chain and SQL contract for autopilot dry-run and paper marker."""

from importlib import import_module
from unittest.mock import Mock

from src.server.services.pack_migrations import BASE_HEAD


def test_206_follows_205_and_extends_state_check_and_marker(monkeypatch):
    migration = import_module("migrations.versions.206_autopilot_paper")
    assert (BASE_HEAD, migration.revision, migration.down_revision) == (
        "206",
        "206",
        "205",
    )
    op = Mock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()
    sql = op.execute.call_args.args[0]
    assert "ADD COLUMN IF NOT EXISTS paper_recorded_at TIMESTAMPTZ" in sql
    assert "DROP CONSTRAINT IF EXISTS autopilot_order_state_check" in sql
    assert "ADD CONSTRAINT autopilot_order_state_check" in sql
    assert "'filled', 'cancelled'" in sql
    assert "'dry_run'" in sql

    op.reset_mock()
    migration.downgrade()
    update, rollback = [c.args[0] for c in op.execute.call_args_list[-2:]]
    assert "state = 'failed'" in update
    assert "WHERE state = 'dry_run'" in update
    assert "DROP COLUMN IF EXISTS paper_recorded_at" in rollback
    assert "'dry_run'" not in rollback
    assert "'filled', 'cancelled'" in rollback

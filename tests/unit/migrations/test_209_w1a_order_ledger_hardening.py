from importlib import import_module
from unittest.mock import Mock

from src.server.services.pack_migrations import BASE_HEAD


def test_209_isolates_open_sides_and_preserves_cancel_responsibility(monkeypatch):
    migration = import_module("migrations.versions.209_w1a_order_ledger_hardening")
    assert (BASE_HEAD, migration.revision, migration.down_revision) == (
        "209",
        "209",
        "208",
    )
    op = Mock()
    monkeypatch.setattr(migration, "op", op)
    migration.upgrade()
    sql = " ".join(c.args[0] for c in op.execute.call_args_list)
    assert (
        "owner_id, trd_env, account_id, symbol, side" in sql and "'cancelling'" in sql
    )
    assert "filled_at TIMESTAMPTZ" in sql and "paper_recorded_qty" in sql
    op.reset_mock()
    migration.downgrade()
    assert "outcome_unknown" in " ".join(c.args[0] for c in op.execute.call_args_list)

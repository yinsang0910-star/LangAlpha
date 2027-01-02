"""Pruning old run detail: what is cleared, what is kept, and the safe default.

Nothing is deleted without a window: ``--days`` or the owner's active
``ops:retention`` asset. Order rows and the run rows themselves are never
touched; only ``rotation_run_item`` and the bulky ``autopilot_run.summary``
arrays outside the window.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from scripts.ops import prune_old_runs as script

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def _normalize(sql: str) -> str:
    return " ".join(sql.split())


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.rowcount = 0
        self._rows: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql: str, params=None):
        text = _normalize(sql)
        self.conn.executed.append((text, params))
        self.rowcount = 0
        if text.startswith("SELECT owner_id FROM rotation_run UNION"):
            self._rows = [{"owner_id": owner} for owner in self.conn.owners]
        elif "AS rotation_runs" in text:
            self._rows = [dict(self.conn.totals)]
        elif text.startswith("SELECT count(*) AS n"):
            self._rows = [{"n": self.conn.rotation_candidates}]
        elif text.startswith("SELECT id::text AS id, summary FROM autopilot_run"):
            self._rows = [dict(row) for row in self.conn.autopilot_rows]
        elif text.startswith("DELETE FROM rotation_run_item"):
            self.rowcount = self.conn.delete_count
        elif text.startswith("UPDATE autopilot_run"):
            self.rowcount = 1
        else:
            raise AssertionError(f"unexpected SQL: {text}")

    async def fetchall(self):
        return list(self._rows)

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, **overrides) -> None:
        self.owners = ["alice", "bob"]
        self.totals = {"rotation_runs": 9, "rotation_run_items": 90, "autopilot_runs": 7}
        self.rotation_candidates = 12
        self.autopilot_rows = [
            {"id": "run-old", "summary": {"skipped": False, "skipped_intents": [1, 2, 3], "reconciliation": [{"a": 1}], "orders": [{"id": "o1"}]}},
            {"id": "run-clean", "summary": {"skipped": True, "orders": [{"id": "o2"}]}},
        ]
        self.delete_count = 12
        self.executed: list[tuple[str, object]] = []
        for key, value in overrides.items():
            setattr(self, key, value)

    def cursor(self, row_factory=None):
        return FakeCursor(self)

    @asynccontextmanager
    async def transaction(self):
        self.transactions = getattr(self, "transactions", 0) + 1
        yield


def _args(**overrides):
    values = {"dsn": None, "owner_id": None, "days": None, "dry_run": False}
    values.update(overrides)
    return type("Args", (), values)()


def _patch_db(monkeypatch, conn: FakeConn) -> None:
    @asynccontextmanager
    async def connection():
        yield conn

    monkeypatch.setattr(script, "get_db_connection", connection)


@pytest.mark.asyncio
async def test_plain_rerun_is_stable():
    summary = {
        "skipped": False,
        "skipped_intents": [{"symbol": "HK.00700"}],
        "reconciliation": [{"order_id": "x"}],
        "orders": [{"id": "o1"}],
    }
    pruned, changed = script.prune_summary(summary)
    assert changed is True
    assert pruned == {
        "skipped": False,
        "orders": [{"id": "o1"}],
        "pruned": {"skipped_intents_count": 1, "reconciliation_count": 1},
    }
    again, changed_again = script.prune_summary(pruned)
    assert changed_again is False and again == pruned
    unchanged, changed_unchanged = script.prune_summary({"skipped": True, "orders": []})
    assert changed_unchanged is False and unchanged == {"skipped": True, "orders": []}


def test_retention_days_come_from_the_scoped_asset():
    assets = [
        {"asset_id": "other", "structured": {"run_detail_days": "bad"}},
        {"asset_id": "a", "structured": None, "version": {"version_no": 2, "structured": {"run_detail_days": 45}}},
    ]
    days, asset = script.retention_days_from_assets(assets)
    assert days == 45 and asset["asset_id"] == "a"
    assert script.retention_days_from_assets([{"structured": {"run_detail_days": 0}}]) == (None, None)
    assert script.retention_days_from_assets([]) == (None, None)


def test_cli_refuses_a_nonpositive_window():
    with pytest.raises(SystemExit):
        script.build_parser().parse_args(["--days", "0"])
    args = script.build_parser().parse_args(["--days", "30", "--dry-run"])
    assert (args.days, args.dry_run) == (30, True)


@pytest.mark.asyncio
async def test_without_a_window_it_only_reports(monkeypatch):
    from src.server.services import private_assets

    conn = FakeConn()
    _patch_db(monkeypatch, conn)
    monkeypatch.setattr(private_assets, "active_policies", AsyncMock(return_value=[]))
    report = await script.prune(_args(owner_id="alice"), now=NOW)

    assert report["dry_run"] is False
    (entry,) = report["owners"]
    assert entry["owner_id"] == "alice"
    assert entry["days"] is None and entry["cleanup"] == "not_configured"
    assert entry["totals"] == conn.totals
    assert entry["deleted"] == {"rotation_run_items": 0, "autopilot_runs": 0}
    assert not any(sql.startswith(("DELETE", "UPDATE")) for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_explicit_days_deletes_old_items_and_trims_summaries(monkeypatch):
    conn = FakeConn()
    _patch_db(monkeypatch, conn)
    report = await script.prune(_args(owner_id="alice", days=30), now=NOW)

    assert report["dry_run"] is False
    (entry,) = report["owners"]
    assert (entry["days"], entry["source"], entry["cleanup"]) == (30, "days", "applied")
    assert entry["eligible"] == {"rotation_run_items": 12, "autopilot_runs": 1}
    assert entry["deleted"] == {"rotation_run_items": 12, "autopilot_runs": 1}
    cutoff = NOW - timedelta(days=30)
    delete = [params for sql, params in conn.executed if sql.startswith("DELETE FROM rotation_run_item")]
    assert delete == [("alice", cutoff)]
    updates = [(params, sql) for sql, params in conn.executed if sql.startswith("UPDATE autopilot_run")]
    assert len(updates) == 1
    params, _sql = updates[0]
    summary, owner, run_id = params
    assert (owner, run_id) == ("alice", "run-old")
    assert summary.obj["orders"] == [{"id": "o1"}]
    assert summary.obj["pruned"] == {"skipped_intents_count": 3, "reconciliation_count": 1}
    assert "skipped_intents" not in summary.obj and "reconciliation" not in summary.obj


@pytest.mark.asyncio
async def test_dry_run_reports_the_candidates_without_writing(monkeypatch):
    conn = FakeConn()
    _patch_db(monkeypatch, conn)
    report = await script.prune(_args(owner_id="alice", days=30, dry_run=True), now=NOW)

    (entry,) = report["owners"]
    assert report["dry_run"] is True and entry["cleanup"] == "dry_run"
    assert entry["eligible"] == {"rotation_run_items": 12, "autopilot_runs": 1}
    assert entry["deleted"] == {"rotation_run_items": 0, "autopilot_runs": 0}
    assert not any(sql.startswith(("DELETE", "UPDATE")) for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_the_asset_supplies_the_window_for_each_owner(monkeypatch):
    from src.server.services import policy_evaluator, private_assets

    conn = FakeConn(owners=["alice", "bob"])
    _patch_db(monkeypatch, conn)
    asset = {
        "asset_id": "retention",
        "structured": {"run_detail_days": 90},
        "version": {"version_no": 1, "structured": {"run_detail_days": 90}},
    }
    policies = AsyncMock(side_effect=lambda owner, **kw: [asset] if owner == "alice" else [])
    monkeypatch.setattr(private_assets, "active_policies", policies)
    record = AsyncMock()
    monkeypatch.setattr(policy_evaluator, "record_asset_use", record)

    report = await script.prune(_args(), now=NOW)

    alice, bob = report["owners"]
    assert (alice["days"], alice["source"], alice["cleanup"]) == (90, "private_asset", "applied")
    assert (bob["days"], bob["cleanup"]) == (None, "not_configured")
    record.assert_awaited_once_with("alice", asset, "ops:retention", set())
    policies.assert_any_await("bob", scope=script.RETENTION_SCOPE)
    delete = [params for sql, params in conn.executed if sql.startswith("DELETE FROM rotation_run_item")]
    assert delete == [("alice", NOW - timedelta(days=90))]

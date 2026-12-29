"""The private-assets lifecycle: propose -> approve -> supersede -> PIT -> rollback -> search.

These drive the real service and router over an in-memory stand-in for
``database/private_assets.py`` (same function contract, same state machine),
so the validation, hashing, PIT selection, audit events and the owner-only
permission gate are exercised without a Postgres server. The SQL itself is
covered by ``tests/integration/test_private_assets_db.py``.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from src.server.app.private_assets import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import private_assets as service
from src.server.services.private_assets import PrivateAssetError, content_hash
from tests.conftest import create_test_app

_TAG = re.compile(r"<[^>]+>")
USER = "test-user-123"
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FakeDb:
    def __init__(self):
        self.assets: dict[str, dict] = {}
        self.versions: dict[str, list[dict]] = {}
        self.events: dict[str, list[dict]] = {}
        self.usages: list[dict] = []
        self._event_no = 0
        self._usage_no = 0

    # -- helpers ---------------------------------------------------------
    def _asset_row(self, asset_id: str, version_no: int) -> dict:
        a = self.assets[asset_id]
        v = next(v for v in self.versions[asset_id] if v["version_no"] == version_no)
        return {**a, "version": dict(v)}

    def _in_force(self, asset_id: str, as_of: datetime) -> dict | None:
        a = self.assets[asset_id]
        if a["status"] != "active":
            return None
        for v in self.versions[asset_id]:
            if v["approved_at"] is None or v["status"] not in ("active", "superseded", "expired"):
                continue
            start, end = v["effective_from"], v["effective_to"]
            if start is not None and start <= as_of and (end is None or as_of < end):
                return v
        return None

    def _event(self, asset_id, event, detail, actor):
        self._event_no += 1
        self.events.setdefault(asset_id, []).insert(
            0, {"event_id": self._event_no, "event": event, "detail": detail, "actor": actor, "at": datetime.now(timezone.utc)}
        )

    async def create_asset_with_candidate(self, **kw) -> dict:
        asset_id = str(uuid4())
        self.assets[asset_id] = {
            "asset_id": asset_id, "owner_id": kw["owner_id"], "kind": kw["kind"],
            "title": kw["title"], "status": "candidate", "current_version_no": 1,
            "created_by": kw["created_by"], "effective_from": None, "effective_to": None,
            "scope": kw["scope"], "created_at": T0, "updated_at": T0,
            "search_text": "", "owner": kw["owner_id"],
        }
        self.versions[asset_id] = [{
            "asset_id": asset_id, "version_no": 1, "title": kw["title"], "body": kw["body"],
            "structured": kw["structured"], "content_hash": kw["content_hash"],
            "parent_version_no": None, "change_reason": kw["change_reason"],
            "evidence": kw["evidence"], "status": "candidate", "changed_by": kw["created_by"],
            "approved_by": None, "approved_at": None,
            "effective_from": kw["effective_from"], "effective_to": kw["effective_to"],
            "created_at": T0,
        }]
        self._event(asset_id, "proposed", {"version_no": 1, "kind": kw["kind"]}, kw["created_by"])
        return self._asset_row(asset_id, 1)

    async def add_candidate_version(self, **kw) -> dict | None:
        asset_id = kw["asset_id"]
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != kw["owner_id"]:
            return None
        next_no = max(v["version_no"] for v in self.versions[asset_id]) + 1
        self.versions[asset_id].append({
            "asset_id": asset_id, "version_no": next_no, "title": kw["title"], "body": kw["body"],
            "structured": kw["structured"], "content_hash": kw["content_hash"],
            "parent_version_no": a["current_version_no"], "change_reason": kw["change_reason"],
            "evidence": kw["evidence"], "status": "candidate", "changed_by": kw["changed_by"],
            "approved_by": None, "approved_at": None,
            "effective_from": kw["effective_from"], "effective_to": kw["effective_to"],
            "created_at": datetime.now(timezone.utc),
        })
        if a["status"] in ("draft", "rejected"):
            a["status"] = "candidate"
        self._event(asset_id, "proposed", {"version_no": next_no}, kw["changed_by"])
        return self._asset_row(asset_id, next_no)

    def _matches(self, asset, kinds, scope):
        if kinds and asset["kind"] not in kinds:
            return False
        if scope and any(asset["scope"].get(k) != v for k, v in scope.items()):
            return False
        return True

    async def list_assets(self, *, owner_id, as_of, kinds=None, scope=None, limit=100, offset=0):
        out = []
        for asset_id, a in self.assets.items():
            if a["owner"] != owner_id or not self._matches(a, kinds, scope):
                continue
            v = self._in_force(asset_id, as_of)
            if v is not None:
                out.append({**{k: v2 for k, v2 in a.items() if k != "search_text"}, "version": dict(v)})
        return out[offset: offset + limit]

    async def get_asset(self, *, asset_id, owner_id, as_of, include_inactive=False):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return None
        if include_inactive:
            return self._asset_row(asset_id, a["current_version_no"])
        v = self._in_force(asset_id, as_of)
        if v is None:
            return None
        return {**{k: v2 for k, v2 in a.items() if k != "search_text"}, "version": dict(v)}

    async def list_versions(self, asset_id, owner_id):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return None
        return sorted(self.versions[asset_id], key=lambda v: -v["version_no"])

    async def list_events(self, asset_id, owner_id):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return None
        return list(self.events.get(asset_id, []))

    def _close_active(self, asset_id, start):
        for v in self.versions[asset_id]:
            if v["status"] == "active":
                v["status"] = "superseded"
                if start > v["effective_from"] and (v["effective_to"] is None or start < v["effective_to"]):
                    v["effective_to"] = start
                yield v["version_no"]

    async def approve_candidate(self, *, asset_id, owner_id, version_no, approved_by, actor, effective_from, effective_to):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return {"error": "not_found"}
        candidates = [v for v in self.versions[asset_id] if v["status"] == "candidate" and (version_no is None or v["version_no"] == version_no)]
        if not candidates:
            return {"error": "no_candidate"}
        cand = max(candidates, key=lambda v: v["version_no"])
        now = datetime.now(timezone.utc)
        start = effective_from or cand["effective_from"] or now
        end = effective_to if effective_to is not None else cand["effective_to"]
        if effective_from is not None and effective_to is None and end and end <= start:
            end = None
        if end is not None and end <= start:
            return {"error": "invalid_window"}
        superseded = list(self._close_active(asset_id, start))
        cand["status"] = "approved"
        next_no = max(v["version_no"] for v in self.versions[asset_id]) + 1
        new_v = {**cand, "version_no": next_no, "parent_version_no": cand["version_no"], "status": "active",
                 "approved_by": approved_by, "approved_at": now, "effective_from": start, "effective_to": end,
                 "created_at": now}
        self.versions[asset_id].append(new_v)
        a.update({"status": "active", "current_version_no": next_no, "title": cand["title"],
                  "effective_from": start, "effective_to": end,
                  "search_text": html.unescape(_TAG.sub(" ", f"{cand['title']} {cand['body']}")).lower()})
        self._event(asset_id, "approved", {"candidate_version_no": cand["version_no"], "version_no": next_no,
                                            "superseded_version_nos": superseded}, actor)
        return self._asset_row(asset_id, next_no)

    async def reject_candidate(self, *, asset_id, owner_id, version_no, actor, reason):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return {"error": "not_found"}
        candidates = [v for v in self.versions[asset_id] if v["status"] == "candidate" and (version_no is None or v["version_no"] == version_no)]
        if not candidates:
            return {"error": "no_candidate"}
        cand = max(candidates, key=lambda v: v["version_no"])
        cand["status"] = "rejected"
        if not any(v["approved_at"] is not None for v in self.versions[asset_id]):
            a["status"] = "rejected"
        self._event(asset_id, "rejected", {"version_no": cand["version_no"], "reason": reason}, actor)
        return self._asset_row(asset_id, cand["version_no"])

    async def rollback_asset(self, *, asset_id, owner_id, to_version_no, approved_by, actor, effective_from, effective_to, reason):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return {"error": "not_found"}
        target = next((v for v in self.versions[asset_id]
                       if v["version_no"] == to_version_no and v["approved_at"] is not None
                       and v["status"] in ("active", "superseded", "expired")), None)
        if target is None:
            return {"error": "not_found_target"}
        now = datetime.now(timezone.utc)
        start = effective_from or now
        end = effective_to
        if end is not None and end <= start:
            return {"error": "invalid_window"}
        superseded = list(self._close_active(asset_id, start))
        next_no = max(v["version_no"] for v in self.versions[asset_id]) + 1
        new_v = {**target, "version_no": next_no, "parent_version_no": target["version_no"],
                 "change_reason": reason or f"rollback to version {to_version_no}",
                 "status": "active", "changed_by": "owner", "approved_by": approved_by,
                 "approved_at": now, "effective_from": start, "effective_to": end, "created_at": now}
        self.versions[asset_id].append(new_v)
        a.update({"status": "active", "current_version_no": next_no, "title": target["title"],
                  "effective_from": start, "effective_to": end,
                  "search_text": html.unescape(_TAG.sub(" ", f"{target['title']} {target['body']}")).lower()})
        self._event(asset_id, "rolled_back", {"to_version_no": to_version_no, "version_no": next_no,
                                              "superseded_version_nos": superseded}, actor)
        return self._asset_row(asset_id, next_no)

    async def search_assets(self, *, owner_id, query, as_of, kinds=None, scope=None, limit=50):
        terms = [t for t in re.split(r"\W+", query.lower()) if t]
        out = []
        for asset_id, a in self.assets.items():
            if a["owner"] != owner_id or not self._matches(a, kinds, scope):
                continue
            v = self._in_force(asset_id, as_of)
            if v is None:
                continue
            text = html.unescape(_TAG.sub(" ", f"{v['title']} {v['body']}")).lower()
            if all(term in text for term in terms):
                out.append({**{k: v2 for k, v2 in a.items() if k != "search_text"}, "version": dict(v)})
        return out[:limit]

    async def record_usage(self, *, asset_id, owner_id, version_no, used_by, context, outcome, used_at):
        a = self.assets.get(asset_id)
        if a is None or a["owner"] != owner_id:
            return None
        no = version_no if version_no is not None else a["current_version_no"]
        if not any(v["version_no"] == no for v in self.versions[asset_id]):
            return None
        self._usage_no += 1
        row = {"usage_id": self._usage_no, "asset_id": asset_id, "version_no": no,
               "used_by": used_by, "context": context, "outcome": outcome,
               "used_at": used_at or datetime.now(timezone.utc)}
        self.usages.append(row)
        return row


@pytest.fixture
def fake(monkeypatch):
    store = FakeDb()
    for name in (
        "create_asset_with_candidate", "add_candidate_version", "list_assets", "get_asset",
        "list_versions", "list_events", "approve_candidate", "reject_candidate",
        "rollback_asset", "search_assets", "record_usage",
    ):
        monkeypatch.setattr(service.db, name, getattr(store, name))
    return store


@pytest.fixture
def app():
    return create_test_app(router)


async def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _propose(title, body="", kind="principle", **extra):
    return {"kind": kind, "title": title, "body": body, "evidence": [{"ref": "doc-1"}], **extra}


@pytest.mark.asyncio
async def test_proposal_is_not_effective_until_the_owner_approves(fake, app):
    async with await _client(app) as client:
        made = await client.post("/api/v1/private-assets", json=_propose("Never average down", "No adding to a losing position."))
        assert made.status_code == 201
        asset = made.json()
        asset_id = asset["asset_id"]
        assert asset["status"] == "candidate"
        assert asset["version"]["status"] == "candidate"
        assert asset["version"]["content_hash"] == content_hash("Never average down", "No adding to a losing position.", {})
        assert len(asset["version"]["evidence"]) == 1

        assert (await client.get("/api/v1/private-assets")).json()["assets"] == []
        assert (await client.get(f"/api/v1/private-assets/{asset_id}")).status_code == 404

        approved = await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})
        assert approved.status_code == 200
        active = approved.json()
        assert active["status"] == "active"
        assert active["current_version_no"] == 2
        assert active["version"]["status"] == "active"
        assert active["version"]["approved_by"] == USER
        assert active["version"]["effective_from"] is not None

        listed = (await client.get("/api/v1/private-assets")).json()["assets"]
        assert [a["asset_id"] for a in listed] == [asset_id]
        assert listed[0]["version"]["version_no"] == 2

        events = (await client.get(f"/api/v1/private-assets/{asset_id}/events")).json()["events"]
        assert [e["event"] for e in events] == ["approved", "proposed"]


@pytest.mark.asyncio
async def test_a_new_version_supersedes_the_old_active_one(fake, app):
    async with await _client(app) as client:
        asset_id = (await client.post("/api/v1/private-assets", json=_propose("Stop loss", "Cut at -8%."))).json()["asset_id"]
        await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})

        revision = await client.post(
            f"/api/v1/private-assets/{asset_id}/proposals",
            json={"title": "Stop loss", "body": "Cut at -10%.", "change_reason": "wider band"},
        )
        assert revision.status_code == 201
        assert revision.json()["version"]["version_no"] == 3
        assert revision.json()["version"]["status"] == "candidate"
        # The active head did not move while the revision is only a candidate.
        head = (await client.get(f"/api/v1/private-assets/{asset_id}")).json()
        assert head["current_version_no"] == 2
        assert "8%" in head["version"]["body"]

        approved = await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})
        assert approved.status_code == 200
        new_head = approved.json()
        assert new_head["current_version_no"] == 4
        assert new_head["version"]["body"] == "Cut at -10%."
        versions = (await client.get(f"/api/v1/private-assets/{asset_id}/versions")).json()["versions"]
        by_no = {v["version_no"]: v for v in versions}
        assert by_no[2]["status"] == "superseded"
        assert by_no[2]["effective_to"] == by_no[4]["effective_from"]
        assert by_no[4]["status"] == "active"
        assert by_no[3]["status"] == "approved"

        events = (await client.get(f"/api/v1/private-assets/{asset_id}/events")).json()["events"]
        assert events[0]["event"] == "approved"
        assert events[0]["detail"]["superseded_version_nos"] == [2]


@pytest.mark.asyncio
async def test_point_in_time_reads_return_the_version_in_force_then(fake, app):
    async with await _client(app) as client:
        asset_id = (await client.post("/api/v1/private-assets", json=_propose("Position cap", "Max 10%."))).json()["asset_id"]
        before = T0 - timedelta(days=1)
        await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={"effective_from": T0.isoformat()})
        later = T0 + timedelta(days=10)
        await client.post(f"/api/v1/private-assets/{asset_id}/proposals", json={"title": "Position cap", "body": "Max 5%."})
        await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={"effective_from": later.isoformat()})

        async def at(when):
            r = await client.get(f"/api/v1/private-assets/{asset_id}", params={"as_of": when.isoformat()})
            return r.json() if r.status_code == 200 else None

        assert await at(before) is None
        old = await at(T0 + timedelta(days=5))
        assert old["version"]["body"] == "Max 10%."
        assert old["version"]["version_no"] == 2
        new = await at(later + timedelta(days=1))
        assert new["version"]["body"] == "Max 5%."

        listed = (await client.get("/api/v1/private-assets", params={"as_of": (T0 + timedelta(days=5)).isoformat()})).json()["assets"]
        assert [a["version"]["body"] for a in listed] == ["Max 10%."]

        # Scheduled expiry: past effective_to the asset is no longer in force.
        expiring = (await client.post("/api/v1/private-assets", json=_propose("Q1 only", "Valid for Q1.", kind="hypothesis"))).json()["asset_id"]
        await client.post(
            f"/api/v1/private-assets/{expiring}/approve",
            json={"effective_from": T0.isoformat(), "effective_to": (T0 + timedelta(days=30)).isoformat()},
        )
        gone = await client.get(f"/api/v1/private-assets/{expiring}", params={"as_of": (T0 + timedelta(days=31)).isoformat()})
        assert gone.status_code == 404


@pytest.mark.asyncio
async def test_rollback_creates_a_new_version_number_with_old_content(fake, app):
    async with await _client(app) as client:
        asset_id = (await client.post("/api/v1/private-assets", json=_propose("Risk budget", "2% per trade."))).json()["asset_id"]
        await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})
        await client.post(f"/api/v1/private-assets/{asset_id}/proposals", json={"title": "Risk budget", "body": "1% per trade."})
        await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})

        rolled = await client.post(f"/api/v1/private-assets/{asset_id}/rollback", json={"to_version_no": 2, "reason": "too tight"})
        assert rolled.status_code == 200
        body = rolled.json()
        assert body["current_version_no"] == 5
        assert body["version"]["version_no"] == 5
        assert body["version"]["body"] == "2% per trade."
        assert body["version"]["parent_version_no"] == 2
        assert body["version"]["change_reason"] == "too tight"
        versions = (await client.get(f"/api/v1/private-assets/{asset_id}/versions")).json()["versions"]
        by_no = {v["version_no"]: v for v in versions}
        assert by_no[4]["status"] == "superseded"
        assert by_no[5]["status"] == "active"

        missing = await client.post(f"/api/v1/private-assets/{asset_id}/rollback", json={"to_version_no": 99})
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_search_hits_active_asset_text_and_respects_filters(fake, app):
    async with await _client(app) as client:
        a = (await client.post("/api/v1/private-assets", json=_propose("Stop loss rule", "<p>Never move a stop <b>wider</b>.</p>", scope={"market": "cn"}))).json()["asset_id"]
        b = (await client.post("/api/v1/private-assets", json=_propose("Options filter", "Sell only covered calls.", kind="framework_rule", scope={"market": "us"}))).json()["asset_id"]
        await client.post(f"/api/v1/private-assets/{a}/approve", json={})
        await client.post(f"/api/v1/private-assets/{b}/approve", json={})

        hit = (await client.get("/api/v1/private-assets/search", params={"q": "stop wider"})).json()["assets"]
        assert [x["asset_id"] for x in hit] == [a]

        by_scope = (await client.get("/api/v1/private-assets/search", params={"q": "covered calls", "scope": '{"market":"us"}'})).json()["assets"]
        assert [x["asset_id"] for x in by_scope] == [b]
        none = (await client.get("/api/v1/private-assets/search", params={"q": "covered calls", "scope": '{"market":"cn"}'})).json()["assets"]
        assert none == []
        by_kind = (await client.get("/api/v1/private-assets/search", params={"q": "calls", "kind": "principle"})).json()["assets"]
        assert by_kind == []

        # An unapproved candidate is never searchable.
        await client.post("/api/v1/private-assets", json=_propose("Unapproved secret", "covered calls secret"))
        assert (await client.get("/api/v1/private-assets/search", params={"q": "unapproved"})).json()["assets"] == []


@pytest.mark.asyncio
async def test_only_the_owner_session_can_approve_reject_or_rollback(fake, app):
    app.dependency_overrides[get_principal] = lambda: Principal(USER, "computer", scopes=("drive:read", "drive:write"), computer_id="c-1")
    async with await _client(app) as client:
        proposed = await client.post("/api/v1/private-assets", json=_propose("Agent proposal", "From a computer token."))
        assert proposed.status_code == 201
        asset = proposed.json()
        assert asset["created_by"] == "agent"
        asset_id = asset["asset_id"]

        for path, payload in (
            ("approve", {}),
            ("reject", {"reason": "no"}),
            ("rollback", {"to_version_no": 1}),
        ):
            refused = await client.post(f"/api/v1/private-assets/{asset_id}/{path}", json=payload)
            assert refused.status_code == 403, path
            assert refused.json()["detail"]["type"] == "forbidden_for_token"

        # The agent may still read proposals and record usage.
        assert (await client.get(f"/api/v1/private-assets/{asset_id}", params={"include_inactive": "true"})).status_code == 200
        usage = await client.post(
            f"/api/v1/private-assets/{asset_id}/usage",
            json={"used_by": "decision:2026-01-02-open", "context": {"symbol": "600519.SH"}, "outcome": {"pnl": -1.2}},
        )
        assert usage.status_code == 201
        assert usage.json()["used_by"] == "decision:2026-01-02-open"
        assert usage.json()["version_no"] == 1


@pytest.mark.asyncio
async def test_reject_and_validation_rules(fake, app):
    async with await _client(app) as client:
        bad = await client.post("/api/v1/private-assets", json={"title": "no kind"})
        assert bad.status_code == 422
        bad_window = await client.post(
            "/api/v1/private-assets",
            json=_propose("Bad window", "x", effective_from="2026-02-01T00:00:00Z", effective_to="2026-01-01T00:00:00Z"),
        )
        assert bad_window.status_code == 422

        asset_id = (await client.post("/api/v1/private-assets", json=_propose("Rejected idea", "Drop it."))).json()["asset_id"]
        rejected = await client.post(f"/api/v1/private-assets/{asset_id}/reject", json={"reason": "not sound"})
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "rejected"
        assert rejected.json()["version"]["status"] == "rejected"
        # Rejected assets are not effective, and there is no candidate left to approve.
        assert (await client.get(f"/api/v1/private-assets/{asset_id}")).status_code == 404
        again = await client.post(f"/api/v1/private-assets/{asset_id}/approve", json={})
        assert again.status_code == 409

        assert (await client.post(f"/api/v1/private-assets/{asset_id}/usage", json={"used_by": "badformat"})).status_code == 422
        assert (await client.get("/api/v1/private-assets/search", params={"q": "   "})).status_code == 422

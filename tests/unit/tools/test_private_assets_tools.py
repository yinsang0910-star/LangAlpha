"""The private-asset agent tools: schema, active+PIT reads, candidate-only propose."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.server.services import private_assets as service
from src.server.services.private_assets import PrivateAssetError
from src.tools.private_assets.tool import (
    get_private_asset,
    propose_private_asset,
    search_private_assets,
)
from tests.unit.server.services.test_private_assets import USER, FakeDb


@pytest.fixture
def fake(monkeypatch):
    store = FakeDb()
    for name in (
        "create_asset_with_candidate",
        "add_candidate_version",
        "list_assets",
        "get_asset",
        "list_versions",
        "list_events",
        "approve_candidate",
        "reject_candidate",
        "rollback_asset",
        "search_assets",
        "record_usage",
    ):
        monkeypatch.setattr(service.db, name, getattr(store, name))
    return store


def _config(user_id: str | None = USER) -> dict:
    return {"configurable": {"user_id": user_id}} if user_id else {"configurable": {}}


def test_tool_schemas_expose_the_documented_arguments():
    search = search_private_assets.tool_call_schema.model_json_schema()
    assert set(search["properties"]) == {"query", "kinds", "scope", "as_of", "limit"}
    assert search["required"] == ["query"]

    get = get_private_asset.tool_call_schema.model_json_schema()
    assert set(get["properties"]) == {"asset_id", "as_of"}
    assert get["required"] == ["asset_id"]

    propose = propose_private_asset.tool_call_schema.model_json_schema()
    assert set(propose["properties"]) == {
        "kind",
        "title",
        "body",
        "structured",
        "evidence",
        "scope",
        "change_reason",
    }
    assert set(propose["required"]) == {"kind", "title"}


@pytest.mark.asyncio
async def test_search_and_get_only_return_active_versions_in_force(fake):
    created = await service.create_proposal(
        USER,
        created_by="agent",
        kind="constraint",
        title="Stop loss rule",
        body="<p>Never move a stop <b>wider</b>.</p>",
        evidence=[{"ref": "note-1"}],
        scope={"market": "cn"},
    )
    asset_id = created["asset_id"]
    before = datetime.now(UTC) - timedelta(days=10)
    started = datetime.now(UTC) - timedelta(days=5)

    # Candidate: neither tool returns it.
    assert "No approved private asset" in await search_private_assets.ainvoke(
        {"query": "stop loss"}, config=_config()
    )

    await service.approve(USER, asset_id, approved_by=USER, effective_from=started)
    hit = await search_private_assets.ainvoke({"query": "stop wider"}, config=_config())
    assert f"[asset:{asset_id} v2]" in hit
    assert "Stop loss rule" in hit
    assert "evidence:" in hit and "note-1" in hit
    assert "Never move a stop" in hit

    # PIT: before the effective window the asset is not returned, after it is.
    assert "No approved private asset" in await search_private_assets.ainvoke(
        {"query": "stop wider", "as_of": before.isoformat()}, config=_config()
    )
    assert f"[asset:{asset_id} v2]" in await search_private_assets.ainvoke(
        {"query": "stop wider", "as_of": started.isoformat()}, config=_config()
    )
    # Kind and scope filters.
    assert "No approved private asset" in await search_private_assets.ainvoke(
        {"query": "stop wider", "kinds": ["hypothesis"]}, config=_config()
    )
    assert "No approved private asset" in await search_private_assets.ainvoke(
        {"query": "stop wider", "scope": {"market": "us"}}, config=_config()
    )
    assert f"[asset:{asset_id} v2]" in await search_private_assets.ainvoke(
        {"query": "stop wider", "scope": {"market": "cn"}, "kinds": ["constraint"]},
        config=_config(),
    )

    full = await get_private_asset.ainvoke({"asset_id": asset_id}, config=_config())
    assert f"[asset:{asset_id} v2]" in full
    assert len(fake.usages) == 1 and fake.usages[0]["version_no"] == 2
    assert "effective:" in full and "..open" in full
    assert "evidence:" in full and "note-1" in full
    assert "content_hash:" in full
    assert "<p>Never move a stop <b>wider</b>.</p>" in full

    missing = await get_private_asset.ainvoke(
        {"asset_id": "00000000-0000-4000-8000-000000000000"}, config=_config()
    )
    assert "No such private asset" in missing
    no_user = await search_private_assets.ainvoke(
        {"query": "stop"}, config=_config(None)
    )
    assert "no user context" in no_user
    bad_time = await get_private_asset.ainvoke(
        {"asset_id": asset_id, "as_of": "not-a-date"}, config=_config()
    )
    assert "ISO-8601" in bad_time


@pytest.mark.asyncio
async def test_propose_creates_a_candidate_that_is_not_effective(fake):
    out = await propose_private_asset.ainvoke(
        {
            "kind": "policy",
            "title": "Max single position",
            "body": "No single position over 10% of NAV.",
            "structured": {"limit": 0.1},
            "evidence": [{"ref": "memo-1"}],
            "scope": {"market": "cn"},
            "change_reason": "observed over-concentration",
        },
        config=_config(),
    )
    assert "Proposed candidate" in out
    assert "Not in force" in out
    asset_id = out.split("[asset:")[1].split(" ")[0]

    with pytest.raises(PrivateAssetError) as refused:
        await service.get_asset(USER, asset_id)
    assert refused.value.code == "not_found"
    assert await service.list_assets(USER) == []
    assert (
        await search_private_assets.ainvoke({"query": "position"}, config=_config())
        == "No approved private asset in force matches."
    )
    stored = await service.get_asset(USER, asset_id, include_inactive=True)
    assert stored["status"] == "candidate"
    assert stored["created_by"] == "agent"
    assert stored["scope"] == {"market": "cn"}
    assert stored["version"]["structured"] == {"limit": 0.1}

    bad_kind = await propose_private_asset.ainvoke(
        {"kind": "not-a-kind", "title": "x"}, config=_config()
    )
    assert "kind must be one of" in bad_kind

    empty_kinds = await search_private_assets.ainvoke(
        {"query": "position", "kinds": []}, config=_config()
    )
    assert "kinds must not be empty" in empty_kinds


@pytest.mark.asyncio
async def test_get_returns_the_full_body_past_the_old_1200_cap(fake):
    body = "prefix " + "x" * 1500 + " tail-marker"
    created = await service.create_proposal(
        USER, created_by="owner", kind="note", title="Long note", body=body
    )
    await service.approve(
        USER,
        created["asset_id"],
        approved_by=USER,
        effective_from=datetime.now(UTC) - timedelta(days=1),
    )
    full = await get_private_asset.ainvoke(
        {"asset_id": created["asset_id"]}, config=_config()
    )
    assert "tail-marker" in full
    assert body in full

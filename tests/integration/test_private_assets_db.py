"""Private assets against real PostgreSQL (migration 198).

Covers the migration, raw jsonb containment (``scope @>``), tsvector search
over HTML-stripped text, CHECK/UNIQUE/FK constraints, FOR UPDATE serialization
of concurrent decisions, and point-in-time reads with non-overlapping windows
(including future-effective rollback and backdated approval).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from src.server.services import private_assets as service
from src.server.services.private_assets import PrivateAssetError, content_hash

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("patched_get_db_connection", "cleanup_tables"),
]


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


async def _propose(owner: str, title: str, body: str, **kw) -> dict:
    return await service.create_proposal(
        owner,
        created_by=kw.pop("created_by", "agent"),
        kind=kw.pop("kind", "principle"),
        title=title,
        body=body,
        **kw,
    )


async def _approve(owner: str, asset_id: str, when: datetime, **kw) -> dict:
    return await service.approve(
        owner, asset_id, approved_by=owner, effective_from=when, **kw
    )


async def test_migration_creates_tables_and_constraints(seed_user, test_db_pool):
    owner = seed_user["user_id"]
    async with test_db_pool.connection() as conn, conn.cursor() as cur:
        for table in (
            "private_asset",
            "private_asset_version",
            "private_asset_usage",
            "private_asset_event",
        ):
            await cur.execute("SELECT to_regclass(%s) AS reg", (table,))
            assert (await cur.fetchone())["reg"] is not None, table

        # Invalid kind is refused by the CHECK constraint.
        with pytest.raises(psycopg.errors.CheckViolation):
            await cur.execute(
                "INSERT INTO private_asset (owner_id, kind, title, created_by) "
                "VALUES (%s, 'not-a-kind', 'x', 'owner')",
                (owner,),
            )

        # An unknown owner is refused by the foreign key.
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await cur.execute(
                "INSERT INTO private_asset (owner_id, kind, title, created_by) "
                "VALUES ('ghost-user', 'principle', 'x', 'owner')"
            )

    asset = await _propose(owner, "Constraint check", "body")
    asset_id = asset["asset_id"]
    async with test_db_pool.connection() as conn, conn.cursor() as cur:
        # UNIQUE (asset_id, version_no).
        with pytest.raises(psycopg.errors.UniqueViolation):
            await cur.execute(
                "INSERT INTO private_asset_version "
                "(asset_id, version_no, title, content_hash, changed_by) "
                "VALUES (%s, 1, 'dup', 'h', 'agent')",
                (asset_id,),
            )
        # effective_to before effective_from is refused.
        with pytest.raises(psycopg.errors.CheckViolation):
            await cur.execute(
                "UPDATE private_asset_version "
                "SET effective_from = NOW(), effective_to = NOW() - INTERVAL '1 day' "
                "WHERE asset_id = %s AND version_no = 1",
                (asset_id,),
            )
        # The version's hash is the canonical SHA-256 of its content.
        await cur.execute(
            "SELECT content_hash AS hash FROM private_asset_version "
            "WHERE asset_id = %s AND version_no = 1",
            (asset_id,),
        )
        assert (await cur.fetchone())["hash"] == content_hash(
            "Constraint check", "body", {}
        )


async def test_propose_approve_pit_scope_search_and_usage(seed_user):
    owner = seed_user["user_id"]
    now = _now()
    t0 = now - timedelta(days=10)

    candidate = await _propose(
        owner,
        "Stop loss rule",
        "<p>Never move a <b>stop</b> wider.</p>",
        scope={"market": "cn", "tags": ["value", "dividend"]},
        evidence=[{"ref": "note-1", "quote": "rule one"}],
        structured={"band": -0.08},
        change_reason="first proposal",
    )
    asset_id = candidate["asset_id"]
    assert candidate["status"] == "candidate"
    assert candidate["version"]["status"] == "candidate"

    # A proposal is effective nowhere until approved.
    assert await service.list_assets(owner) == []
    with pytest.raises(PrivateAssetError) as refused:
        await service.get_asset(owner, asset_id)
    assert refused.value.code == "not_found"
    assert await service.search(owner, "stop wider") == []
    head = await service.get_asset(owner, asset_id, include_inactive=True)
    assert head["version"]["version_no"] == 1
    assert head["version"]["evidence"] == [{"ref": "note-1", "quote": "rule one"}]

    active = await _approve(owner, asset_id, t0)
    assert active["status"] == "active"
    assert active["current_version_no"] == 2
    assert active["version"]["status"] == "active"
    assert active["version"]["approved_by"] == owner
    assert active["version"]["content_hash"] == candidate["version"]["content_hash"]
    assert active["version"]["effective_from"] == t0
    assert active["version"]["effective_to"] is None

    # Raw jsonb containment on scope.
    assert [
        a["asset_id"] for a in await service.list_assets(owner, scope={"market": "cn"})
    ] == [asset_id]
    assert [
        a["asset_id"]
        for a in await service.list_assets(owner, scope={"tags": ["value"]})
    ] == [asset_id]
    assert [
        a["asset_id"] for a in await service.list_assets(owner, kinds=["principle"])
    ] == [asset_id]
    assert await service.list_assets(owner, scope={"market": "us"}) == []
    assert await service.list_assets(owner, kinds=["hypothesis"]) == []

    # tsvector search over HTML-stripped title+body, with the same filters.
    for query in ("stop loss", "stop wider", "never move", "wider"):
        hits = await service.search(owner, query)
        assert [a["asset_id"] for a in hits] == [asset_id], query
    assert await service.search(owner, "wider", scope={"market": "cn"}) != []
    assert await service.search(owner, "wider", scope={"market": "us"}) == []
    assert await service.search(owner, "wider", kinds=["hypothesis"]) == []

    # Usage only records approved versions: version 1 is the unapproved candidate.
    with pytest.raises(PrivateAssetError) as not_approved:
        await service.record_usage(owner, asset_id, version_no=1, used_by="decision:d1")
    assert not_approved.value.code == "invalid_request"
    usage = await service.record_usage(
        owner,
        asset_id,
        used_by="decision:d2",
        context={"symbol": "600519.SH"},
        outcome={"pnl": -1.2},
    )
    assert usage["version_no"] == 2
    assert usage["used_by"] == "decision:d2"

    # Revision: candidate stays out of the effective timeline until approved.
    revision = await service.create_proposal(
        owner,
        created_by="owner",
        title="Stop loss rule",
        body="<p>Cut at -10%.</p>",
        change_reason="wider band",
        asset_id=asset_id,
    )
    assert revision["version"]["version_no"] == 3
    assert (await service.get_asset(owner, asset_id))["version"]["version_no"] == 2
    assert await service.search(owner, "cut") == []

    t1 = datetime.now(UTC)
    approved = await _approve(owner, asset_id, t1)
    assert approved["version"]["version_no"] == 4
    assert approved["version"]["body"] == "<p>Cut at -10%.</p>"
    assert await service.search(owner, "cut") != []
    assert await service.search(owner, "wider") == []  # search follows the active head

    versions = {
        v["version_no"]: v for v in await service.list_versions(owner, asset_id)
    }
    assert versions[2]["status"] == "superseded"
    assert versions[2]["effective_to"] == t1
    assert versions[3]["status"] == "approved"
    assert versions[4]["status"] == "active"

    # Both approval and effective time must have been reached.
    with pytest.raises(PrivateAssetError) as missing:
        await service.get_asset(owner, asset_id, as_of=t0 + timedelta(days=1))
    assert missing.value.code == "not_found"
    for number in (2, 4):
        when = versions[number]["approved_at"]
        one = await service.get_asset(owner, asset_id, as_of=when)
        assert one["version"]["version_no"] == number
        listed = await service.list_assets(owner, as_of=when)
        assert [a["version"]["version_no"] for a in listed] == [number]

    # A rejected revision leaves the active head in place.
    await service.create_proposal(
        owner,
        created_by="agent",
        title="Stop loss rule",
        body="nope",
        asset_id=asset_id,
    )
    rejected = await service.reject(owner, asset_id, reason="not sound")
    assert rejected["version"]["status"] == "rejected"
    assert (await service.get_asset(owner, asset_id))["version"]["version_no"] == 4

    events = await service.list_events(owner, asset_id)
    assert [e["event"] for e in events][:3] == ["rejected", "proposed", "approved"]
    assert all(e["event"] != "rolled_back" for e in events)

    # Revisions cannot change scope.
    with pytest.raises(PrivateAssetError) as scoped:
        await service.create_proposal(
            owner,
            created_by="owner",
            title="x",
            body="y",
            scope={"market": "us"},
            asset_id=asset_id,
        )
    assert scoped.value.code == "invalid_request"


async def test_future_effective_rollback_and_backdated_approval(seed_user):
    owner = seed_user["user_id"]
    now = _now()
    past20 = now - timedelta(days=20)
    past10 = now - timedelta(days=10)
    past5 = now - timedelta(days=5)
    past1 = now - timedelta(days=1)
    future5 = now + timedelta(days=5)

    # A future-effective version, then rollback to an earlier version before it starts.
    asset = await _propose(owner, "Timing", "v1 text")
    asset_id = asset["asset_id"]
    await _approve(owner, asset_id, past10)
    await service.create_proposal(
        owner, created_by="owner", title="Timing", body="v2 text", asset_id=asset_id
    )
    scheduled = await _approve(owner, asset_id, future5)
    assert (
        await service.get_asset(
            owner, asset_id, as_of=scheduled["version"]["approved_at"]
        )
    )["version"]["version_no"] == 2

    rolled = await service.rollback(
        owner, asset_id, to_version_no=2, approved_by=owner, effective_from=past1
    )
    assert rolled["version"]["body"] == "v1 text"
    assert rolled["version"]["version_no"] == 5
    versions = {
        v["version_no"]: v for v in await service.list_versions(owner, asset_id)
    }
    assert versions[2]["effective_to"] == past1
    assert versions[4]["status"] == "superseded"
    assert versions[4]["effective_to"] == versions[4]["effective_from"] == future5

    assert await service.list_assets(owner, as_of=past10 + timedelta(days=1)) == []
    for when, expected in (
        (rolled["version"]["approved_at"], 5),
        (future5 + timedelta(days=1), 5),
    ):
        one = await service.get_asset(owner, asset_id, as_of=when)
        assert one["version"]["version_no"] == expected, when
        listed = await service.list_assets(owner, as_of=when)
        assert [a["version"]["version_no"] for a in listed] == [expected], when

    # Backdated approval earlier than the old active version's start.
    other = await _propose(owner, "Backfill", "old body")
    other_id = other["asset_id"]
    await _approve(owner, other_id, past5)
    await service.create_proposal(
        owner, created_by="owner", title="Backfill", body="new body", asset_id=other_id
    )
    await _approve(owner, other_id, past20)
    other_versions = {
        v["version_no"]: v for v in await service.list_versions(owner, other_id)
    }
    assert other_versions[2]["status"] == "superseded"
    assert (
        other_versions[2]["effective_from"]
        == other_versions[2]["effective_to"]
        == past5
    )
    for when in (past20 + timedelta(days=1), past5 + timedelta(days=1), now):
        with pytest.raises(PrivateAssetError) as missing:
            await service.get_asset(owner, other_id, as_of=when)
        assert missing.value.code == "not_found"
        assert all(
            a["asset_id"] != other_id
            for a in await service.list_assets(owner, as_of=when)
        )
    when = other_versions[4]["approved_at"]
    one = await service.get_asset(owner, other_id, as_of=when)
    assert one["version"]["body"] == "new body"
    assert [
        a["version"]["version_no"]
        for a in await service.list_assets(owner, as_of=when)
        if a["asset_id"] == other_id
    ] == [4]


async def test_concurrent_approve_is_serialized_by_for_update(seed_user):
    owner = seed_user["user_id"]
    asset = await _propose(owner, "Race", "body")
    asset_id = asset["asset_id"]

    results = await asyncio.gather(
        _approve(owner, asset_id, _now()),
        _approve(owner, asset_id, _now()),
        return_exceptions=True,
    )
    successes = [r for r in results if isinstance(r, dict)]
    failures = [r for r in results if isinstance(r, PrivateAssetError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == "conflict"

    versions = await service.list_versions(owner, asset_id)
    assert [v["status"] for v in versions].count("active") == 1
    assert max(v["version_no"] for v in versions) == 2


async def test_reject_expiry_naive_times_and_usage_rules(seed_user):
    owner = seed_user["user_id"]
    now = _now()

    rejected_asset = await _propose(owner, "Rejected idea", "Drop it.")
    rejected_id = rejected_asset["asset_id"]
    rejected = await service.reject(owner, rejected_id, reason="not sound")
    assert rejected["status"] == "rejected"
    assert rejected["version"]["status"] == "rejected"
    with pytest.raises(PrivateAssetError) as gone:
        await service.get_asset(owner, rejected_id)
    assert gone.value.code == "not_found"
    with pytest.raises(PrivateAssetError) as no_candidate:
        await _approve(owner, rejected_id, now)
    assert no_candidate.value.code == "conflict"
    with pytest.raises(PrivateAssetError):
        await service.record_usage(
            owner, rejected_id, version_no=1, used_by="decision:x"
        )

    # Expiry: effective_to in the past hides the asset at now but not before it.
    expiring = await _propose(owner, "Q1 only", "Valid for Q1.")
    expiring_id = expiring["asset_id"]
    await service.approve(
        owner,
        expiring_id,
        approved_by=owner,
        effective_from=now - timedelta(days=10),
        effective_to=now - timedelta(days=1),
    )
    assert await service.list_assets(owner) == []
    with pytest.raises(PrivateAssetError):
        await service.get_asset(owner, expiring_id)
    with pytest.raises(PrivateAssetError) as missing:
        await service.get_asset(owner, expiring_id, as_of=now - timedelta(days=5))
    assert missing.value.code == "not_found"

    # Naive datetimes are read as UTC and persisted as aware UTC.
    naive = await _propose(owner, "Naive time", "body")
    naive_id = naive["asset_id"]
    approved = await service.approve(
        owner,
        naive_id,
        approved_by=owner,
        effective_from=datetime(2026, 1, 1, 12, 0, 0),
    )
    assert approved["version"]["effective_from"] == datetime(2026, 1, 1, 12, tzinfo=UTC)

    # A rejected/expired history still refuses usage of an unapproved candidate version.
    revision = await service.create_proposal(
        owner, created_by="agent", title="Naive time", body="rev", asset_id=naive_id
    )
    with pytest.raises(PrivateAssetError) as pending:
        await service.record_usage(
            owner,
            naive_id,
            version_no=revision["version"]["version_no"],
            used_by="decision:y",
        )
    assert pending.value.code == "invalid_request"


async def test_expanded_kinds_and_active_policies(seed_user):
    owner = seed_user["user_id"]
    now = _now()
    started = now - timedelta(days=1)

    constraint = await _propose(owner, "Position cap", "Max 10%.", kind="constraint")
    policy = await _propose(owner, "Risk policy", "Cut losses.", kind="policy")
    hypothesis = await _propose(owner, "A guess", "Maybe up.", kind="hypothesis")
    note = await _propose(owner, "A note", "Remember this.", kind="note")
    for asset in (constraint, policy, hypothesis, note):
        await _approve(owner, asset["asset_id"], started)

    assert await service.active_policies(owner, as_of=now) == []
    policies = await service.active_policies(owner)
    assert {p["asset_id"] for p in policies} == {
        constraint["asset_id"],
        policy["asset_id"],
    }
    assert {p["kind"] for p in policies} == {"constraint", "policy"}
    assert await service.active_policies(owner, as_of=started - timedelta(days=1)) == []


async def test_status_filter_lists_and_searches_candidates(seed_user):
    owner = seed_user["user_id"]
    now = _now()

    live = await _propose(owner, "Live universe", "<p>Invest in quality.</p>")
    pending = await _propose(
        owner, "Pending universe", "<p>Buy only index funds.</p>"
    )
    approved = await _approve(owner, live["asset_id"], now - timedelta(days=1))
    now = approved["version"]["approved_at"]

    # Default listing and search stay active-only.
    assert [
        a["asset_id"] for a in await service.list_assets(owner, as_of=now)
    ] == [live["asset_id"]]
    assert [
        a["asset_id"]
        for a in await service.search(owner, "universe", as_of=now)
    ] == [live["asset_id"]]
    assert await service.search(owner, "index funds", as_of=now) == []

    candidates = await service.list_assets(owner, as_of=now, status="candidate")
    assert [a["asset_id"] for a in candidates] == [pending["asset_id"]]
    assert candidates[0]["version"]["status"] == "candidate"

    both = await service.list_assets(owner, as_of=now, status="all")
    assert {a["asset_id"] for a in both} == {
        live["asset_id"],
        pending["asset_id"],
    }
    by_id = {a["asset_id"]: a for a in both}
    assert by_id[live["asset_id"]]["version"]["status"] == "active"
    assert by_id[pending["asset_id"]]["version"]["status"] == "candidate"

    # Candidate search matches the pending version's text, and "all" covers both.
    hit = await service.search(owner, "index funds", as_of=now, status="candidate")
    assert [a["asset_id"] for a in hit] == [pending["asset_id"]]
    both_hit = await service.search(owner, "universe", as_of=now, status="all")
    assert {a["asset_id"] for a in both_hit} == {
        live["asset_id"],
        pending["asset_id"],
    }

    # A candidate revision on an active asset joins the candidate view; approving
    # it removes the pending version from that view.
    await service.create_proposal(
        owner,
        created_by="agent",
        title="Live universe",
        body="Revision only",
        asset_id=live["asset_id"],
    )
    candidates = await service.list_assets(owner, as_of=now, status="candidate")
    assert {a["asset_id"] for a in candidates} == {
        live["asset_id"],
        pending["asset_id"],
    }
    await _approve(owner, pending["asset_id"], now)
    candidates = await service.list_assets(owner, as_of=now, status="candidate")
    assert [a["asset_id"] for a in candidates] == [live["asset_id"]]

    # Another owner's rows never leak into these views.
    assert await service.list_assets("someone-else", as_of=now, status="all") == []

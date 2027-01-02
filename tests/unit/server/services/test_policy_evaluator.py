"""Constraint-asset evaluation: full paging, scope isolation, priorities, PIT, conditions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from src.server.models.policy import Condition, PolicySpec
from src.server.services import private_assets as service
from src.server.services.policy_evaluator import (
    PAGE_SIZE,
    PolicyEvaluationError,
    evaluate,
    evaluate_condition,
    input_digest,
    scope_matches,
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


async def _policy(
    structured: dict,
    *,
    kind: str = "policy",
    scope: dict | None = None,
    title: str = "Rule",
    owner: str = USER,
    approve: bool = True,
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
) -> str:
    now = datetime.now(UTC)
    created = await service.create_proposal(
        owner,
        created_by="owner",
        kind=kind,
        title=title,
        body="",
        structured=structured,
        scope=scope or {},
    )
    if approve:
        await service.approve(
            owner,
            created["asset_id"],
            approved_by=owner,
            effective_from=effective_from or now - timedelta(days=1),
            effective_to=effective_to,
        )
    return created["asset_id"]


@pytest.mark.asyncio
async def test_rule_after_200_assets_is_loaded_and_effective(fake):
    for i in range(PAGE_SIZE):
        await _policy(
            {"effect": "allow", "priority": 0},
            scope={"symbol": "OTHER"},
            title=f"Filler {i}",
        )
    target = await _policy(
        {"effect": "deny", "priority": 5, "reason": "block AAPL"},
        scope={"symbol": "US.AAPL"},
        title="201st rule",
    )
    result = await evaluate("order.place", {"symbol": "US.AAPL"}, None, USER)
    assert result.verdict == "deny"
    assert [m.asset_id for m in result.matched] == [target]
    assert result.matched[0].priority == 5
    assert result.matched[0].version == 2


@pytest.mark.asyncio
async def test_cross_account_and_owner_isolation(fake):
    await _policy(
        {"effect": "deny", "priority": 5, "reason": "account A blocked"},
        scope={"account": "A"},
    )
    denied = await evaluate("order.place", {"account": "A"}, None, USER)
    assert denied.verdict == "deny"
    for context in ({"account": "B"}, {}, {"account": "a2"}):
        result = await evaluate("order.place", context, None, USER)
        assert result.verdict == "allow", context
    other = await evaluate("order.place", {"account": "A"}, None, "other-owner")
    assert other.verdict == "allow"
    assert other.matched == []


@pytest.mark.asyncio
async def test_same_priority_tie_break_and_priority_override(fake):
    await _policy({"effect": "allow", "priority": 5}, scope={"symbol": "TIE"})
    await _policy(
        {"effect": "require_approval", "priority": 5}, scope={"symbol": "TIE"}
    )
    await _policy({"effect": "deny", "priority": 5}, scope={"symbol": "TIE"})
    assert (await evaluate("a", {"symbol": "TIE"}, None, USER)).verdict == "deny"

    await _policy({"effect": "allow", "priority": 5}, scope={"symbol": "RA"})
    await _policy({"effect": "require_approval", "priority": 5}, scope={"symbol": "RA"})
    assert (
        await evaluate("a", {"symbol": "RA"}, None, USER)
    ).verdict == "require_approval"

    await _policy({"effect": "deny", "priority": 1}, scope={"symbol": "HI_ALLOW"})
    await _policy({"effect": "allow", "priority": 10}, scope={"symbol": "HI_ALLOW"})
    assert (await evaluate("a", {"symbol": "HI_ALLOW"}, None, USER)).verdict == "allow"

    await _policy({"effect": "allow", "priority": 1}, scope={"symbol": "HI_DENY"})
    await _policy({"effect": "deny", "priority": 10}, scope={"symbol": "HI_DENY"})
    assert (await evaluate("a", {"symbol": "HI_DENY"}, None, USER)).verdict == "deny"


@pytest.mark.asyncio
async def test_notify_only_notes_and_never_changes_the_verdict(fake):
    notify = await _policy(
        {"effect": "notify", "priority": 100, "reason": "watch this"},
        scope={"symbol": "N1"},
    )
    result = await evaluate("a", {"symbol": "N1"}, None, USER)
    assert result.verdict == "allow"
    assert [m.asset_id for m in result.matched] == [notify]
    assert result.reasons == ["notify: watch this"]

    await _policy({"effect": "deny", "priority": 10}, scope={"symbol": "N2"})
    notify2 = await _policy(
        {"effect": "notify", "priority": 100}, scope={"symbol": "N2"}
    )
    result = await evaluate("a", {"symbol": "N2"}, None, USER)
    assert result.verdict == "deny"
    assert {m.asset_id for m in result.matched} == {notify2} | {
        m.asset_id for m in result.matched if m.effect == "deny"
    }


@pytest.mark.asyncio
async def test_no_match_allows_and_digest_is_stable(fake):
    result = await evaluate("order.place", {"symbol": "US.AAPL"}, None, USER)
    assert result.verdict == "allow"
    assert result.matched == []
    assert result.reasons == []
    assert result.input_digest == input_digest({"symbol": "US.AAPL"})

    a = input_digest({"b": 1, "a": {"y": 2, "x": [1, 2]}})
    b = input_digest({"a": {"x": [1, 2], "y": 2}, "b": 1})
    assert a == b
    assert a != input_digest({"b": 1, "a": {"y": 2, "x": [2, 1]}})


@pytest.mark.asyncio
async def test_read_failure_raises_but_malformed_policy_is_skipped(fake, monkeypatch):
    async def broken(**_):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "list_assets", broken)
    with pytest.raises(PolicyEvaluationError, match="policy read failed"):
        await evaluate("a", {}, None, USER)

    monkeypatch.undo()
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
    await _policy({"effect": "block"}, scope={"symbol": "X"})
    assert (await evaluate("a", {"symbol": "Y"}, None, USER)).verdict == "allow"
    assert (await evaluate("a", {"symbol": "X"}, None, USER)).verdict == "allow"
    with pytest.raises(PolicyEvaluationError, match="owner_id"):
        await evaluate("a", {}, None, "")


@pytest.mark.asyncio
async def test_point_in_time_controls_which_policies_apply(fake):
    now = datetime.now(UTC)
    await _policy(
        {"effect": "deny", "priority": 5, "reason": "expired window"},
        scope={"symbol": "PIT"},
        effective_from=now - timedelta(days=10),
        effective_to=now - timedelta(days=1),
    )
    await _policy(
        {"effect": "deny", "priority": 5, "reason": "future window"},
        scope={"symbol": "PIT"},
        effective_from=now + timedelta(days=1),
    )
    await _policy(
        {"effect": "deny", "priority": 5, "reason": "candidate only"},
        scope={"symbol": "PIT"},
        approve=False,
    )
    assert (await evaluate("a", {"symbol": "PIT"}, now, USER)).verdict == "allow"
    past = await evaluate("a", {"symbol": "PIT"}, now - timedelta(days=5), USER)
    # The expired rule was approved after the replay date.
    assert past.verdict == "allow" and not past.matched
    future = await evaluate("a", {"symbol": "PIT"}, now + timedelta(days=2), USER)
    assert future.verdict == "deny"
    assert [m.reason for m in future.matched] == ["future window"]


def _cond(spec: dict) -> Condition:
    return PolicySpec.model_validate({"when": spec}).when


def test_when_all_any_not_and_leaf_operator_boundaries():
    facts = {"x": 10, "position": {"pnl_pct": -0.06}, "flag": True, "tag": "DEMO"}
    def leaf(indicator, op, value):
        return _cond({"indicator": indicator, "op": op, "value": value})

    assert evaluate_condition(leaf("x", "<=", 10), facts) is True
    assert evaluate_condition(leaf("x", "<", 10), facts) is False
    assert evaluate_condition(leaf("x", ">=", 10), facts) is True
    assert evaluate_condition(leaf("x", ">", 10), facts) is False
    assert evaluate_condition(leaf("x", "==", 10), facts) is True
    assert evaluate_condition(leaf("x", "==", 10.0), facts) is True
    assert evaluate_condition(leaf("x", "!=", 9), facts) is True
    assert evaluate_condition(leaf("position.pnl_pct", "<=", -0.05), facts) is True
    assert evaluate_condition(leaf("flag", "==", True), facts) is True
    assert evaluate_condition(leaf("flag", "==", 1), facts) is False
    assert evaluate_condition(leaf("flag", "<", 2), facts) is False
    assert evaluate_condition(leaf("tag", "==", "demo"), facts) is True
    assert evaluate_condition(leaf("missing", "==", 1), facts) is False

    assert evaluate_condition(_cond({"all": []}), facts) is True
    assert evaluate_condition(_cond({"any": []}), facts) is False
    both = {
        "all": [
            {"indicator": "x", "op": ">=", "value": 10},
            {
                "any": [
                    {"indicator": "x", "op": "<", "value": 0},
                    {"not": {"indicator": "position.pnl_pct", "op": ">", "value": 0}},
                ]
            },
        ]
    }
    assert evaluate_condition(_cond(both), facts) is True
    assert (
        evaluate_condition(
            _cond({"not": {"indicator": "x", "op": ">", "value": 10}}), facts
        )
        is True
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"effect": "block"},
        {"v": 2},
        {"when": {"indicator": "x", "op": "<=>", "value": 1}},
        {"when": {"indicator": "x", "op": "<="}},
        {"when": {"indicator": "x", "op": "<=", "value": "ten"}},
        {"when": {"all": [{"indicator": "x", "op": "==", "value": 1}], "any": []}},
        {"when": {"all": [], "indicator": "x"}},
        {"when": {"indicator": "x", "op": "==", "value": 1, "extra": 1}},
        {"unknown": True},
    ],
)
def test_policy_spec_refuses_malformed_shapes(bad):
    with pytest.raises(ValidationError):
        PolicySpec.model_validate(bad)


def test_policy_spec_defaults_are_valid_and_always_true():
    spec = PolicySpec.model_validate({})
    assert (spec.v, spec.effect, spec.priority, spec.reason) == (1, "allow", 0, "")
    assert evaluate_condition(spec.when, {}) is True


def test_scope_matching_keys_values_and_containment():
    facts = {
        "subject": "owner",
        "account": "A1",
        "trd_env": "REAL",
        "market": "us",
        "symbol": "US.AAPL",
        "tool": "place_order",
        "action": "order.place",
        "meta": {"env": "prod", "tier": 2},
    }
    assert scope_matches({}, facts) is True
    assert (
        scope_matches(
            {
                "subject": "OWNER",
                "account": "a1",
                "trd_env": "real",
                "market": "US",
                "symbol": "us.aapl",
                "tool": "place_order",
                "action": ["order.place", "order.cancel"],
            },
            facts,
        )
        is True
    )
    assert scope_matches({"meta": {"env": "prod"}}, facts) is True
    assert scope_matches({"meta": {"tier": 3}}, facts) is False
    assert scope_matches({"symbol": ["MSFT", "us.aapl"]}, facts) is True
    assert scope_matches({"symbol": ["MSFT"]}, facts) is False
    assert scope_matches({"account": "A2"}, facts) is False
    assert scope_matches({"missing_key": "x"}, facts) is False


@pytest.mark.asyncio
async def test_action_argument_feeds_action_scope_and_auth_pattern_alpha(fake):
    # 授权甲: a global fallback require_approval plus a higher-priority scoped allow.
    await _policy(
        {"effect": "require_approval", "priority": 1, "reason": "default confirm"},
        scope={},
    )
    await _policy(
        {"effect": "allow", "priority": 10, "reason": "allowed order"},
        scope={"action": "order.place", "symbol": "US.AAPL", "trd_env": "SIMULATE"},
    )
    allowed = await evaluate(
        "order.place",
        {"symbol": "US.AAPL", "trd_env": "simulate"},
        None,
        USER,
    )
    assert allowed.verdict == "allow"
    assert [m.effect for m in allowed.matched] == ["allow", "require_approval"]
    fallback = await evaluate(
        "order.place", {"symbol": "US.MSFT", "trd_env": "SIMULATE"}, None, USER
    )
    assert fallback.verdict == "require_approval"
    assert fallback.matched[0].reason == "default confirm"
    wrong_action = await evaluate(
        "order.cancel",
        {"symbol": "US.AAPL", "trd_env": "SIMULATE", "tool": "cancel_order"},
        None,
        USER,
    )
    assert wrong_action.verdict == "require_approval"


@pytest.mark.asyncio
async def test_policy_usage_once_per_version_per_run(fake, monkeypatch):
    from unittest.mock import AsyncMock

    asset_id = await _policy({"effect": "notify"}, scope={"account": "A"})
    used = AsyncMock()
    monkeypatch.setattr(service, "record_usage", used)
    seen = set()
    for account in ("B", "A", "A"):
        await evaluate(
            "order.place",
            {"account": account},
            None,
            USER,
            used_by="autopilot:run",
            used_assets=seen,
        )
    used.assert_awaited_once()
    assert (
        used.await_args.args == (USER, asset_id)
        and used.await_args.kwargs["version_no"] > 0
    )

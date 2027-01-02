"""Allocation planning: normalization, caps, reserve, invalid configs, owner scope."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.server.app.allocation import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import allocation as service

pytestmark = pytest.mark.pack("finance")

OWNER = "owner-a"
OTHER = "owner-b"

CONFIG = {
    "reserve_pct": 0.20,
    "per_position_max_pct": 0.10,
    "strategies": [
        {
            "name": "core",
            "weight": 3,
            "max_weight": 0.50,
            "enabled": True,
            "max_positions": 4,
        },
        {"name": "sat", "weight": 1, "max_weight": 1.0, "enabled": True},
        {"name": "off", "weight": 0, "max_weight": 0, "enabled": False},
    ],
}


@pytest.mark.asyncio
async def test_plan_normalizes_weights_caps_redistribute_and_reserve():
    plan = await service.plan_allocation(OWNER, 100_000, config=CONFIG)
    assert plan["owner_id"] == OWNER
    assert plan["reserve_amount"] == pytest.approx(20_000)
    assert plan["deployable_amount"] == pytest.approx(80_000)
    assert plan["per_position_max_amount"] == pytest.approx(10_000)
    rows = {s["name"]: s for s in plan["strategies"]}
    assert rows["core"]["normalized_weight"] == pytest.approx(0.5)
    assert rows["sat"]["normalized_weight"] == pytest.approx(0.5)
    assert rows["core"]["allocated_amount"] == pytest.approx(40_000)
    assert rows["sat"]["allocated_amount"] == pytest.approx(40_000)
    assert rows["core"]["per_position_cap"] == pytest.approx(10_000)
    assert rows["sat"]["per_position_cap"] == pytest.approx(10_000)
    assert rows["off"]["normalized_weight"] == 0.0
    assert rows["off"]["allocated_amount"] == 0.0
    assert rows["off"]["per_position_cap"] == 0.0
    assert rows["off"]["max_weight"] == 0.0
    assert plan["allocated_total"] == pytest.approx(80_000)
    assert plan["total_with_reserve"] == pytest.approx(100_000)
    assert plan["within_total_capital"] is True


@pytest.mark.asyncio
async def test_disabled_strategy_ignores_weight_caps():
    cfg = {
        **CONFIG,
        "strategies": [
            {"name": "on", "weight": 1, "max_weight": 1.0, "enabled": True},
            {"name": "off", "weight": 0, "max_weight": 2.5, "enabled": False},
        ],
    }
    plan = await service.plan_allocation(OWNER, 100_000, config=cfg)
    rows = {s["name"]: s for s in plan["strategies"]}
    assert rows["on"]["allocated_amount"] == pytest.approx(80_000)
    assert rows["off"]["allocated_amount"] == 0.0
    assert rows["off"]["max_weight"] == pytest.approx(2.5)
    assert plan["within_total_capital"] is True


@pytest.mark.asyncio
async def test_max_positions_caps_per_position_below_global_cap():
    cfg = {
        "reserve_pct": 0.0,
        "per_position_max_pct": 0.25,
        "strategies": [
            {
                "name": "a",
                "weight": 1,
                "max_weight": 0.5,
                "enabled": True,
                "max_positions": 4,
            },
            {"name": "b", "weight": 1, "max_weight": 1.0, "enabled": True},
        ],
    }
    plan = await service.plan_allocation(OWNER, 80_000, config=cfg)
    rows = {s["name"]: s for s in plan["strategies"]}
    # deployable 80k, equal split 40k each; global cap = 20k.
    assert rows["a"]["allocated_amount"] == pytest.approx(40_000)
    assert rows["a"]["per_position_cap"] == pytest.approx(10_000)
    assert rows["b"]["per_position_cap"] == pytest.approx(20_000)
    assert plan["total_with_reserve"] <= 80_000


@pytest.mark.parametrize(
    "cfg",
    [
        {},
        {"per_position_max_pct": 0.1, "strategies": CONFIG["strategies"]},
        {"reserve_pct": 0.1, "strategies": CONFIG["strategies"]},
        {"reserve_pct": 0.1, "per_position_max_pct": 0.1},
        {**CONFIG, "extra": 1},
        {**CONFIG, "reserve_pct": -0.1},
        {**CONFIG, "reserve_pct": 1.0},
        {**CONFIG, "reserve_pct": 1.5},
        {**CONFIG, "reserve_pct": True},
        {**CONFIG, "per_position_max_pct": 0},
        {**CONFIG, "per_position_max_pct": 1.1},
        {**CONFIG, "strategies": []},
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 1, "enabled": True},
                {"name": "a", "weight": 1, "max_weight": 1, "enabled": True},
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 0, "max_weight": 1, "enabled": True}
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": -1, "max_weight": 1, "enabled": False}
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 0, "enabled": True}
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 0.4, "enabled": True},
                {"name": "b", "weight": 1, "max_weight": 0.4, "enabled": True},
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 1, "enabled": False}
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {
                    "name": "a",
                    "weight": 1,
                    "max_weight": 1,
                    "enabled": True,
                    "max_positions": 0,
                }
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {
                    "name": "a",
                    "weight": 1,
                    "max_weight": 1,
                    "enabled": True,
                    "max_positions": 1.5,
                }
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 1, "enabled": "yes"}
            ],
        },
        {
            **CONFIG,
            "strategies": [
                {"name": "a", "weight": 1, "max_weight": 1, "enabled": True, "x": 1}
            ],
        },
        {
            **CONFIG,
            "strategies": [{"name": "a", "weight": 1, "max_weight": 1}],
        },
        {**CONFIG, "strategies": ["a"]},
    ],
)
@pytest.mark.asyncio
async def test_invalid_configs_are_rejected(cfg):
    with pytest.raises(service.AllocationInvalid):
        await service.plan_allocation(OWNER, 100_000, config=cfg)


@pytest.mark.asyncio
async def test_invalid_capital_and_owner_are_rejected():
    for bad in (0, -1, float("nan"), float("inf"), True, "1000", None):
        with pytest.raises(service.AllocationInvalid):
            await service.plan_allocation(OWNER, bad, config=CONFIG)
    with pytest.raises(service.AllocationInvalid):
        await service.plan_allocation("", 100_000, config=CONFIG)
    with pytest.raises(service.AllocationInvalid):
        await service.plan_allocation(None, 100_000, config=CONFIG)


CFG_B = {
    "reserve_pct": 0.50,
    "per_position_max_pct": 0.05,
    "strategies": [{"name": "other", "weight": 1, "max_weight": 1.0, "enabled": True}],
}


@pytest.mark.asyncio
async def test_config_comes_from_owners_active_private_assets(monkeypatch):
    called: list[dict] = []

    async def active_policies(owner_id, **kwargs):
        called.append({"owner_id": owner_id, **kwargs})
        if owner_id == OWNER:
            return [{"structured": CONFIG}]
        if owner_id == OTHER:
            return [{"version": {"structured": CFG_B}}]
        return []

    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies", active_policies
    )
    as_of = date(2026, 3, 15)
    own = await service.plan_allocation(OWNER, 100_000, as_of=as_of)
    other = await service.plan_allocation(OTHER, 100_000)
    assert own["reserve_amount"] == pytest.approx(20_000)
    assert other["reserve_amount"] == pytest.approx(50_000)
    assert [s["name"] for s in other["strategies"]] == ["other"]
    assert called[0]["owner_id"] == OWNER
    assert called[0]["scope"] == service.POLICY_SCOPE
    assert called[0]["as_of"] == datetime(2026, 3, 15, tzinfo=UTC)
    assert called[1]["owner_id"] == OTHER and called[1]["as_of"] is None

    with pytest.raises(service.AllocationConfigMissing, match="allocation"):
        await service.plan_allocation("owner-c", 100_000)

    async def invalid_asset(owner_id, **kwargs):
        return [{"structured": {"reserve_pct": 2}}]

    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies", invalid_asset
    )
    with pytest.raises(service.AllocationInvalid):
        await service.plan_allocation(OWNER, 100_000)


@pytest.mark.asyncio
async def test_missing_config_is_clear_error(monkeypatch):
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[]),
    )
    with pytest.raises(service.AllocationConfigMissing) as exc:
        await service.plan_allocation(OWNER, 100_000)
    assert exc.value.code == "config_missing"
    assert "reserve_pct" in exc.value.message


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


@pytest.mark.asyncio
async def test_api_plan_and_config(api_app, monkeypatch):
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/allocation/plan",
            json={"total_capital": 100_000, "config": CONFIG},
        )
        assert response.status_code == 200, response.text
        plan = response.json()
        assert plan["owner_id"] == OWNER
        assert plan["within_total_capital"] is True

        bad = await client.post(
            "/api/v1/allocation/plan",
            json={"total_capital": 100_000, "config": {"reserve_pct": 0.1}},
        )
        assert bad.status_code == 422

        monkeypatch.setattr(
            service,
            "load_allocation_config",
            AsyncMock(return_value=service.validate_config(CONFIG)),
        )
        from_config = await client.post(
            "/api/v1/allocation/plan", json={"total_capital": 100_000}
        )
        assert from_config.status_code == 200
        assert from_config.json()["reserve_amount"] == pytest.approx(20_000)

        read_config = await client.get("/api/v1/allocation/config")
        assert read_config.status_code == 200
        assert read_config.json()["config"]["reserve_pct"] == pytest.approx(0.2)

        monkeypatch.setattr(
            service,
            "load_allocation_config",
            AsyncMock(side_effect=service.AllocationConfigMissing("no config")),
        )
        missing = await client.get("/api/v1/allocation/config")
        assert missing.status_code == 422
        assert missing.json()["detail"]["type"] == "config_missing"
        missing_plan = await client.post(
            "/api/v1/allocation/plan", json={"total_capital": 100_000}
        )
        assert missing_plan.status_code == 422

    api_app.dependency_overrides[get_principal] = lambda: _principal(OWNER, "computer")
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        refused = await client.post(
            "/api/v1/allocation/plan",
            json={"total_capital": 100_000, "config": CONFIG},
        )
        assert refused.status_code == 403


def test_regression_account_cash_and_strategy_occupancy():
    plan = service.compute_plan(
        OWNER,
        100,
        CONFIG,
        account_id="paper",
        currency="USD",
        cash=40,
        frozen=10,
        invested={"core": 39, "sat": 21},
    )
    assert plan["available_cash"] == 10
    assert sum(s["available_amount"] for s in plan["strategies"]) <= 10
    assert plan["strategies"][0]["per_position_cap"] <= 1


def test_frozen_pending_is_not_charged_twice_or_reused():
    plan = service.compute_plan(
        OWNER,
        100,
        CONFIG,
        account_id="a",
        currency="HKD",
        cash=100,
        frozen=15,
        pending={"sat": 15},
    )
    assert plan["available_cash"] == 65
    assert [s["available_amount"] for s in plan["strategies"]] == [40, 25, 0]
    assert service.compute_plan(OWNER, 100, CONFIG)["available_cash"] is None


@pytest.mark.asyncio
async def test_config_records_adopted_version_even_if_usage_store_fails(
    monkeypatch, caplog
):
    asset = {"asset_id": "a", "version": {"version_no": 2, "structured": CONFIG}}
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[asset]),
    )
    record = AsyncMock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr("src.server.services.private_assets.record_usage", record)
    assert await service.load_allocation_config(OWNER) == service.validate_config(
        CONFIG
    )
    record.assert_awaited_once_with(
        OWNER, "a", version_no=2, used_by="allocation:config"
    )
    assert "Failed to record asset usage" in caplog.text

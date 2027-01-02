"""Rotation: config-driven filtering, scoring, hysteresis, persistence, API.

All data is synthetic; the database module is replaced by an in-memory fake
with the same contract as ``database/rotation.py``.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.server.app.rotation import router
from src.server.dependencies.principal import Principal, get_principal
from src.server.services import rotation as service

pytestmark = pytest.mark.pack("finance")

OWNER = "owner-a"
OTHER = "owner-b"
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
AS_OF = date(2026, 1, 10)

CONFIG = {
    "universe": {"markets": ["US"], "min_price": 1.0, "min_turnover": 1000.0},
    "factors": {
        "momentum": {"window": 3, "weight": 0.5},
        "trend": {"window": 3, "weight": 0.3},
        "volatility": {"window": 3, "weight": 0.1},
        "volume_ratio": {"window": 3, "weight": 0.1},
    },
    "selection": {
        "max_positions": 2,
        "enter_rank": 2,
        "exit_rank": 3,
        "min_score": 0.0,
    },
}


def make_bars(
    closes: list[float],
    volumes: list[float] | None = None,
    start: date = date(2026, 1, 5),
) -> list[dict]:
    volumes = volumes or [1_000_000.0] * len(closes)
    return [
        {
            "time_key": (start + timedelta(days=i)).isoformat(),
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volumes[i],
        }
        for i, close in enumerate(closes)
    ]


def snapshot(code: str, last_price: float = 10.0, turnover: float = 5000.0) -> dict:
    return {
        "code": code,
        "last_price": last_price,
        "turnover": turnover,
        "as_of": "2026-01-09T21:00:00Z",
    }


def universe():
    """AAA > BBB > CCC by momentum/trend; all pass the filter on AS_OF."""
    closes = {
        "AAA.US": [10.0, 11.0, 12.0, 13.0, 14.0],
        "BBB.US": [10.0, 10.2, 10.4, 10.6, 10.8],
        "CCC.US": [10.0, 10.0, 10.0, 10.0, 10.0],
    }
    bars = {code: make_bars(c) for code, c in closes.items()}
    snaps = [snapshot(code) for code in closes]
    return snaps, bars


class FakeDb:
    """In-memory stand-in for ``src.server.database.rotation``."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.items: dict[str, list[dict]] = {}

    async def create_run(self, owner_id: str, **fields) -> dict:
        run_id = str(uuid.uuid4())
        items = [dict(item) for item in fields.pop("items")]
        for item in items:
            item.setdefault("id", str(uuid.uuid4()))
            item["run_id"] = run_id
        run = {
            "id": run_id,
            "owner_id": owner_id,
            "created_at": NOW,
            **fields,
        }
        self.runs[run_id] = run
        self.items[run_id] = items
        return {**run, "items": items}

    async def list_runs(self, owner_id: str, *, limit: int = 100) -> list[dict]:
        rows = [dict(r) for r in self.runs.values() if r["owner_id"] == owner_id]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows[:limit]

    async def get_run(self, owner_id: str, run_id: str) -> dict | None:
        run = self.runs.get(run_id)
        if run is None or run["owner_id"] != owner_id:
            return None
        return {**run, "items": [dict(i) for i in self.items[run_id]]}

    async def run_owner(self, run_id: str) -> str | None:
        run = self.runs.get(run_id)
        return run["owner_id"] if run else None


def test_validate_config_accepts_and_normalizes():
    cfg = service.validate_config(CONFIG)
    assert cfg["universe"]["markets"] == ["US"]
    assert list(cfg["factors"]) == ["momentum", "trend", "volatility", "volume_ratio"]
    assert cfg["selection"]["exit_rank"] == 3


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("universe"),
        lambda c: c["universe"].pop("markets"),
        lambda c: c["universe"].update(markets=[]),
        lambda c: c.update(factors={}),
        lambda c: c["factors"].update(bogus={"window": 3, "weight": 1}),
        lambda c: c["factors"]["momentum"].update(window=0),
        lambda c: c["factors"]["momentum"].update(weight=-1),
        lambda c: c["factors"].update(
            momentum={"window": 3, "weight": 0},
            trend={"window": 3, "weight": 0},
            volatility={"window": 3, "weight": 0},
            volume_ratio={"window": 3, "weight": 0},
        ),
        lambda c: c["selection"].update(exit_rank=1, enter_rank=2),
        lambda c: c["selection"].update(max_positions=0),
        lambda c: c["selection"].update(min_score="high"),
    ],
)
def test_validate_config_rejects_bad_shapes(mutate):
    bad = copy.deepcopy(CONFIG)
    mutate(bad)
    with pytest.raises(service.RotationInvalid):
        service.validate_config(bad)


@pytest.mark.asyncio
async def test_missing_config_is_clear_error(monkeypatch):
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[]),
    )
    snaps, bars = universe()
    with pytest.raises(service.RotationConfigMissing) as exc:
        await service.run_rotation(OWNER, [], snaps, bars, AS_OF, db_module=FakeDb())
    assert exc.value.code == "config_missing"
    assert "rotation" in str(exc.value) and "config" in str(exc.value)


def test_filtering_marks_skips_with_reasons():
    snaps, bars = universe()
    snaps += [
        snapshot("HKD.US", last_price=0.5),  # below min_price
        snapshot("LOW.US", turnover=10.0),  # below min_turnover
        {"code": "NOPRICE.US", "turnover": 5000.0},
        {"code": "NOTURN.US", "last_price": 10.0},
        snapshot("TOKYO.T"),
    ]
    bars["LOW.US"] = bars["HKD.US"] = bars["AAA.US"]
    result = service.score_universe(CONFIG, snaps, bars, AS_OF, extra_codes=["GONE.US"])
    assert [r["code"] for r in result["ranked"]] == ["AAA.US", "BBB.US", "CCC.US"]
    reasons = {s["code"]: s["reason"] for s in result["skipped"]}
    assert "min_price" in reasons["HKD.US"]
    assert "min_turnover" in reasons["LOW.US"]
    assert "last_price" in reasons["NOPRICE.US"]
    assert "turnover" in reasons["NOTURN.US"]
    assert "market" in reasons["TOKYO.T"]
    assert reasons["GONE.US"] == "no snapshot"
    assert result["universe_count"] == 9


def test_scoring_ranks_by_weighted_percentiles():
    snaps, bars = universe()
    result = service.score_universe(CONFIG, snaps, bars, AS_OF)
    ranked = result["ranked"]
    assert [r["rank"] for r in ranked] == [1, 2, 3]
    assert [r["code"] for r in ranked] == ["AAA.US", "BBB.US", "CCC.US"]
    scores = [r["score"] for r in ranked]
    assert scores == sorted(scores, reverse=True)
    assert all(0.0 <= s <= 1.0 for s in scores)
    for row in ranked:
        factors = row["factors"]
        assert set(factors) == set(CONFIG["factors"])
        total = sum(f["contribution"] for f in factors.values())
        assert total == pytest.approx(row["score"])
    # Momentum raw for AAA: close 14 / close[-4] 11 - 1
    assert ranked[0]["factors"]["momentum"]["raw"] == pytest.approx(14.0 / 11.0 - 1.0)
    # AAA is the best momentum/trend: (count_less + 0.5 * count_equal) / 3.
    top = (2 + 0.5) / 3
    assert ranked[0]["factors"]["momentum"]["percentile"] == pytest.approx(top)
    assert ranked[0]["factors"]["trend"]["percentile"] == pytest.approx(top)


def test_insufficient_bars_and_missing_data_are_skipped():
    snaps, bars = universe()
    bars["SHORT.US"] = make_bars([10.0, 10.1])
    snaps.append(snapshot("SHORT.US"))
    bars["NOVOL.US"] = [
        {"time_key": b["time_key"], "close": b["close"]}
        for b in make_bars([10.0, 10.5, 11.0, 12.0, 13.0])
    ]
    snaps.append(snapshot("NOVOL.US"))
    bars["UNSORTED.US"] = list(reversed(make_bars([10.0, 11.0, 12.0, 13.0, 14.0])))
    snaps.append(snapshot("UNSORTED.US"))
    result = service.score_universe(CONFIG, snaps, bars, AS_OF)
    reasons = {s["code"]: s["reason"] for s in result["skipped"]}
    assert "momentum(3) needs 4" in reasons["SHORT.US"]
    assert "volume" in reasons["NOVOL.US"]
    assert "strictly ascending" in reasons["UNSORTED.US"]
    assert "AAA.US" in {r["code"] for r in result["ranked"]}


def test_no_lookahead_future_bars_do_not_change_scores():
    snaps, bars = universe()
    baseline = service.score_universe(CONFIG, snaps, bars, AS_OF)
    # A future bar (after as_of) with an absurd price must be ignored.
    bars["BBB.US"] = bars["BBB.US"] + make_bars([999.0], start=date(2026, 2, 1))
    # Even a huge future tail for every code changes nothing.
    for code in bars:
        bars[code] = bars[code] + make_bars([0.01], start=date(2026, 3, 1))
    after = service.score_universe(CONFIG, snaps, bars, AS_OF)
    assert after["ranked"] == baseline["ranked"]
    # as_of 2026-01-05 sees only the strictly earlier bars Jan 1-4 (the Jan 5
    # same-day bar is not closed yet), so it equals scoring those four bars.
    earlier_snaps = [{**x, "as_of": "2026-01-08T21:00:00Z"} for x in snaps]
    earlier = service.score_universe(CONFIG, earlier_snaps, bars, date(2026, 1, 9))
    trimmed = {code: rows[:4] for code, rows in bars.items()}
    expected = service.score_universe(CONFIG, earlier_snaps, trimmed, date(2026, 1, 9))
    assert earlier["ranked"] == expected["ranked"]
    assert len(earlier["ranked"]) == 3
    # as_of 2026-01-04 keeps Jan 1-3 only: too few for momentum(3).
    too_early = service.score_universe(CONFIG, snaps, bars, date(2026, 1, 4))
    assert too_early["ranked"] == []


def test_select_closed_bars_drops_as_of_day_and_future_bars():
    bars = make_bars([10.0, 11.0, 12.0], start=date(2026, 1, 1))
    # Dates: Jan 1, 2, 3. as_of Jan 3 excludes the same-day bar; Jan 2 includes
    # Jan 1-2; future bars are always dropped.
    assert [b["time_key"] for b in service.select_closed_bars(bars, "2026-01-03")] == [
        "2026-01-01",
        "2026-01-02",
    ]
    assert [b["time_key"] for b in service.select_closed_bars(bars, "2026-01-02")] == [
        "2026-01-01"
    ]
    # The legacy inclusive rule is opt-in only.
    assert [
        b["time_key"]
        for b in service.select_closed_bars(bars, "2026-01-03", closed_bars_only=False)
    ] == ["2026-01-01", "2026-01-02", "2026-01-03"]
    # An explicit closed flag overrides the date rule.
    flagged = [
        {**bars[0], "closed": True},
        {**bars[1], "closed": False},
        bars[2],
    ]
    assert [
        b["time_key"] for b in service.select_closed_bars(flagged, "2026-01-03")
    ] == ["2026-01-01"]
    # closed=True on a future bar is still dropped.
    assert service.select_closed_bars([{**bars[2], "closed": True}], "2026-01-02") == []
    with pytest.raises(ValueError):
        service.select_closed_bars("not-a-list", "2026-01-03")
    with pytest.raises(ValueError):
        service.select_closed_bars([{"close": 1.0}], "2026-01-03")


def test_same_day_as_of_bar_does_not_change_scores():
    snaps, bars = universe()
    baseline = service.score_universe(CONFIG, snaps, bars, AS_OF)
    # Add a bar dated exactly on as_of with an absurd close for every code:
    # it has not closed at as_of and must leave the scores untouched.
    with_same_day = {
        code: rows + make_bars([999.0], start=AS_OF) for code, rows in bars.items()
    }
    after = service.score_universe(CONFIG, snaps, with_same_day, AS_OF)
    assert after["ranked"] == baseline["ranked"]
    # An inclusive date flag cannot override the exchange close.
    inclusive = service.score_universe(
        CONFIG, snaps, with_same_day, AS_OF, closed_bars_only=False
    )
    assert inclusive["ranked"] == baseline["ranked"]


def _ranked(*codes_scores):
    return [
        {"code": code, "rank": i, "score": score, "factors": {}}
        for i, (code, score) in enumerate(codes_scores, start=1)
    ]


def _actions(items):
    return {item["code"]: item["action"] for item in items}


def test_actions_hysteresis_slots_and_exits():
    ranked = _ranked(("A.US", 0.9), ("B.US", 0.8), ("C.US", 0.7), ("D.US", 0.6))
    skipped = [{"code": "E.US", "reason": "no closed bars"}]
    current = ["C.US", "D.US", "E.US"]
    selection = {
        "max_positions": 2,
        "enter_rank": 2,
        "exit_rank": 3,
        "min_score": 0.0,
    }
    items = service.decide_actions(ranked, skipped, current, selection)
    actions = _actions(items)
    # C held rank 3 <= exit_rank 3 -> hold (hysteresis), fills 1 of 2 slots.
    assert actions["C.US"] == "hold"
    # D held rank 4 > exit_rank 3 -> exit.
    assert actions["D.US"] == "exit"
    assert actions["E.US"] == "hold"
    assert actions["A.US"] == "watch"
    # B rank 2 qualifies but no slot left.
    assert actions["B.US"] == "watch"
    assert "no free slot" in next(i for i in items if i["code"] == "B.US")["reason"]

    # Lowering enter_rank and raising min_score blocks the entry.
    strict = {**selection, "max_positions": 3, "enter_rank": 1, "min_score": 0.95}
    items = service.decide_actions(ranked, [], [], strict)
    actions = _actions(items)
    assert (
        actions["A.US"] == "watch"
        and "min_score" in next(i for i in items if i["code"] == "A.US")["reason"]
    )
    assert actions["B.US"] == "watch"


def test_actions_cap_holds_at_max_positions():
    ranked = _ranked(("A.US", 0.9), ("B.US", 0.8), ("C.US", 0.7))
    selection = {
        "max_positions": 1,
        "enter_rank": 2,
        "exit_rank": 3,
        "min_score": 0.0,
    }
    items = service.decide_actions(ranked, [], ["A.US", "B.US"], selection)
    actions = _actions(items)
    assert actions["A.US"] == "hold"
    assert actions["B.US"] == "exit"
    assert "max_positions" in next(i for i in items if i["code"] == "B.US")["reason"]


@pytest.mark.asyncio
async def test_run_rotation_persists_and_uses_policy_config(monkeypatch):
    db = FakeDb()
    snaps, bars = universe()
    monkeypatch.setattr(
        "src.server.services.private_assets.active_policies",
        AsyncMock(return_value=[{"structured": CONFIG}]),
    )
    run = await service.run_rotation(
        OWNER, ["CCC.US"], snaps, bars, AS_OF, db_module=db
    )
    assert run["status"] == "done"
    assert run["error"] is None
    assert run["trigger"] == "api"
    assert run["universe_count"] == 3
    assert run["ranked_count"] == 3
    assert run["config"]["decision_time"] == "2026-01-10T00:00:00+00:00"
    assert run["config"]["universe"] == service.validate_config(CONFIG)["universe"]
    actions = {i["code"]: i["action"] for i in run["items"]}
    assert actions["AAA.US"] == "enter"  # rank 1, one free slot (CCC held)
    assert actions["CCC.US"] == "hold"  # rank 3 <= exit_rank 3, hysteresis
    assert actions["BBB.US"] == "watch"  # rank 2 <= enter_rank but no slot
    stored = await service.get_run(OWNER, run["id"], db_module=db)
    assert [i["code"] for i in stored["items"]] == ["AAA.US", "BBB.US", "CCC.US"]

    explicit = await service.run_rotation(
        OWNER, [], snaps, bars, AS_OF, config=CONFIG, db_module=db
    )
    assert explicit["status"] == "done"
    listed = await service.list_runs(OWNER, db_module=db)
    assert len(listed) == 2


@pytest.mark.asyncio
async def test_owner_isolation(monkeypatch):
    db = FakeDb()
    snaps, bars = universe()
    run = await service.run_rotation(
        OWNER, [], snaps, bars, AS_OF, config=CONFIG, db_module=db
    )
    assert await service.list_runs(OTHER, db_module=db) == []
    with pytest.raises(service.RotationForbidden):
        await service.get_run(OTHER, run["id"], db_module=db)
    with pytest.raises(service.RotationNotFound):
        await service.get_run(OWNER, str(uuid.uuid4()), db_module=db)
    with pytest.raises(service.RotationNotFound):
        await service.get_run(OWNER, "not-a-uuid", db_module=db)


def _principal(user_id=OWNER, auth="session"):
    return Principal(user_id, auth)


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    return app


def _run_row(**overrides):
    row = {
        "id": "11111111-1111-1111-1111-111111111111",
        "owner_id": OWNER,
        "created_at": NOW,
        "trigger": "api",
        "config": service.validate_config(CONFIG),
        "universe_count": 3,
        "ranked_count": 3,
        "status": "done",
        "error": None,
        "items": [
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "run_id": "11111111-1111-1111-1111-111111111111",
                "code": "AAA.US",
                "rank": 1,
                "score": 0.9,
                "factors": {"momentum": {"raw": 0.4}},
                "action": "enter",
                "reason": "rank 1 <= enter_rank 2",
            }
        ],
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_api_routes_use_session_owner_and_require_data(api_app, monkeypatch):
    row = _run_row()
    monkeypatch.setattr(service, "run_rotation", AsyncMock(return_value=row))
    monkeypatch.setattr(service, "list_runs", AsyncMock(return_value=[row]))
    monkeypatch.setattr(service, "get_run", AsyncMock(return_value=row))
    snaps, bars = universe()

    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://test"
    ) as client:
        # Body owner is ignored: the session user is always used.
        response = await client.post(
            "/api/v1/rotation/run",
            json={
                "owner": "evil",
                "owner_id": "evil",
                "current_symbols": ["CCC.US"],
                "as_of": AS_OF.isoformat(),
                "snapshots": snaps,
                "bars_by_code": bars,
            },
        )
        assert response.status_code == 200
        assert response.json()["items"][0]["action"] == "enter"
        assert service.run_rotation.await_args.args[0] == OWNER

        # symbols without bars: 422 telling the caller data is required.
        missing = await client.post(
            "/api/v1/rotation/run",
            json={
                "as_of": AS_OF.isoformat(),
                "snapshots": snaps,
                "symbols": ["AAA.US"],
            },
        )
        assert missing.status_code == 422
        assert "需提供数据" in missing.json()["detail"]["message"]

        # snapshots without bars is also 422.
        no_snaps = await client.post(
            "/api/v1/rotation/run",
            json={"as_of": AS_OF.isoformat(), "bars_by_code": bars},
        )
        assert no_snaps.status_code == 422

        listed = await client.get("/api/v1/rotation/runs")
        assert listed.status_code == 200
        assert len(listed.json()["runs"]) == 1
        detail = await client.get(f"/api/v1/rotation/runs/{row['id']}")
        assert detail.status_code == 200
        assert detail.json()["items"][0]["code"] == "AAA.US"
        assert service.get_run.await_args.args[0] == OWNER


@pytest.mark.asyncio
async def test_api_maps_config_missing_and_requires_session(monkeypatch):
    monkeypatch.setattr(
        service,
        "run_rotation",
        AsyncMock(side_effect=service.RotationConfigMissing("no active config")),
    )
    snaps, _bars = universe()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_principal] = lambda: _principal()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/rotation/run",
            json={"as_of": AS_OF.isoformat(), "snapshots": snaps},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["type"] == "config_missing"
        assert "no active config" in response.json()["detail"]["message"]

    token_app = FastAPI()
    token_app.include_router(router)
    token_app.dependency_overrides[get_principal] = lambda: _principal(auth="token")
    async with AsyncClient(
        transport=ASGITransport(app=token_app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/rotation/run",
            json={"as_of": AS_OF.isoformat(), "snapshots": snaps},
        )
        assert response.status_code == 403


def test_regression_missing_snapshot_reserves_slot_and_prefix_market():
    assert service._code_market("HK.00700", {}) == "HK"
    snaps, bars = universe()
    scored = service.score_universe(CONFIG, snaps, bars, AS_OF, extra_codes=["HELD.US"])
    items = service.decide_actions(
        scored["ranked"], scored["skipped"], ["HELD.US"], CONFIG["selection"]
    )
    assert next(i for i in items if i["code"] == "HELD.US")["action"] == "hold"
    assert sum(i["action"] == "enter" for i in items) == 1


def test_market_local_populations_and_explicit_elimination():
    snaps, bars = universe()
    bars["HK.00700"] = bars["AAA.US"]
    snaps.append(snapshot("HK.00700", turnover=2000))
    cfg = {
        **CONFIG,
        "universe": {
            "markets": ["HK", "US"],
            "min_price": {"US": 1, "HK": 1},
            "min_turnover": {"US": 3000, "HK": 1000},
        },
    }
    scored = service.score_universe(cfg, snaps, bars, AS_OF)
    hk = next(x for x in scored["ranked"] if x["market"] == "HK")
    assert (
        hk["rank"] == 1
        and hk["currency"] == "HKD"
        and hk["score"] == pytest.approx(0.5)
    )
    assert scored["populations"]["HK"] == ["HK.00700"]
    snaps[0]["turnover"] = 100
    snaps[1]["suspension"] = True
    snaps[2]["as_of"] = "2026-01-10T03:00:00Z"
    result = service.score_universe(cfg, snaps, bars, AS_OF)
    actions = _actions(
        service.decide_actions(
            result["ranked"], result["skipped"], list(bars)[:3], cfg["selection"]
        )
    )
    assert actions == {
        "AAA.US": "exit",
        "BBB.US": "hold",
        "CCC.US": "hold",
        "HK.00700": "watch",
    }


def test_exchange_close_even_with_explicit_closed_flag():
    bar = {"time_key": "2026-12-30", "closed": True}
    at = datetime.fromisoformat("2026-12-31T01:00:00+08:00")
    assert service.select_closed_bars([bar], at, market="US") == []
    assert service.select_closed_bars([bar], at, market="HK") == [bar]
    assert service.select_closed_bars(
        [{"time_key": "2026-07-02"}], "2026-07-02T20:00:00Z", market="US"
    )


@pytest.mark.parametrize("key", ["min_price", "min_turnover"])
def test_multi_market_requires_complete_currency_limits(key):
    universe = {
        "markets": ["HK", "US"],
        "min_price": {"HK": 1, "US": 2},
        "min_turnover": {"HK": 10, "US": 20},
    }
    for invalid in (1, {"HK": 1}):
        with pytest.raises(service.RotationInvalid, match=key):
            service.validate_config({**CONFIG, "universe": {**universe, key: invalid}})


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
    assert await service.load_rotation_config(OWNER) == service.validate_config(CONFIG)
    record.assert_awaited_once_with(OWNER, "a", version_no=2, used_by="rotation:config")
    assert "Failed to record asset usage" in caplog.text

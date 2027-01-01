import pytest


def test_attribution():
    from src.server.services.daily_review import attribution

    parts = attribution(dict(initial_equity=100, pnl_b=6, gross_diff=-2), 0.03, 3)
    assert parts == pytest.approx(dict(beta=3, selection=3, timing=-2, execution=-1))


def test_four_alert_sources():
    from src.server.services.daily_review import alerts_for

    alerts = alerts_for(
        [dict(code="US.A", filled_qty=1, avg_price=2, order_id="fill")],
        [dict(kind="qty", finding_id="diff")],
        [
            dict(
                id="halt",
                summary=dict(
                    cancel_errors=[dict(order_id="cancel")], risk=dict(block_all=True)
                ),
            )
        ],
    )
    assert {a.split()[-1] for a in alerts} == {"fill", "diff", "cancel", "halt"}


@pytest.mark.parametrize(
    "market,currency", [("HK", "HKD"), ("US", "USD"), ("CN", "CNY")]
)
def test_single_market_snapshot(market, currency):
    from src.server.services.daily_review import _snapshot_currency

    for missing in (None, "N/A", ""):
        assert _snapshot_currency(dict(currency=missing, markets=[market])) == currency
    with pytest.raises(ValueError):
        _snapshot_currency(dict(currency=None, markets=["HK", "US"]))
    with pytest.raises(ValueError):
        _snapshot_currency(dict(currency="USD", markets=["HK"]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing,legacy", [(None, False), ("US.A", False), ("US.B", False), (None, True)]
)
async def test_review_preopen_fallback_and_missing_prices(monkeypatch, missing, legacy):
    from datetime import datetime, UTC
    from unittest.mock import AsyncMock, MagicMock
    from src.server.services.daily_review import daily_review

    def instant(hour):
        return datetime(2026, 1, 5, hour, tzinfo=UTC)

    def snapshot(hour):
        return [
            dict(
                snapshot_id=hour,
                cash=100,
                total_assets=100,
                observed_at=instant(hour),
                currency=None,
                markets=["US"],
            )
        ]

    conn = MagicMock()
    cursor = conn.cursor.return_value.__aenter__.return_value
    cursor.execute = AsyncMock()
    trades = []
    propose = AsyncMock()
    if legacy:
        trades = [
            dict(id=note, paper_trial_id="trial", net_return=-0.2, note=note)
            for note in ("[legacy_backfilled]", "legacy_close")
        ]
        monkeypatch.setattr("src.server.database.paper_trials.get_trial", AsyncMock())
        monkeypatch.setattr("src.server.services.paper_trials.review_due", AsyncMock())
        monkeypatch.setattr("src.server.services.strategy_trials.propose_once", propose)
    cursor.fetchall = AsyncMock(
        side_effect=[[], snapshot(13), snapshot(22), [], [], [], [], trades]
    )
    monkeypatch.setattr(
        "src.server.database.pool.get_db_connection",
        lambda: MagicMock(__aenter__=AsyncMock(return_value=conn)),
    )
    monkeypatch.setattr(
        "src.server.database.conversation.threads_read.get_thread_owner_id",
        AsyncMock(return_value="owner"),
    )
    monkeypatch.setattr(
        "src.server.database.rotation.get_run",
        AsyncMock(
            return_value=dict(
                status="done",
                created_at=instant(15),
                items=[dict(code="US.A", action="enter")],
            )
        ),
    )
    monkeypatch.setattr(
        "src.server.database.ledger.list_snapshot_positions", AsyncMock(return_value=[])
    )
    monkeypatch.setattr("src.server.database.runs.outbox.enqueue_hooks", AsyncMock())

    def bars(codes, **kwargs):
        return {
            c: [dict(date="2026-01-02", close=10)]
            + ([] if missing == c else [dict(date="2026-01-05", close=11)])
            for c in codes
        }

    monkeypatch.setattr("scripts.ops.aodink_market.fetch_daily_bars", bars)
    result = await daily_review(
        "owner",
        account_id=1,
        market="US",
        day="2026-01-05",
        thread_id="t",
        rotation_id="r",
        benchmark="US.B",
        comparison={},
        thresholds={"loss_return": -0.1} if legacy else {},
    )
    assert "ASC" in cursor.execute.await_args_list[1].args[0]
    if missing:
        assert result["missing"] == [missing] and result["status"] == "skipped"
    else:
        assert result["currency"] == "USD" and result["losses"] == []
        if legacy:
            assert "p.note" in cursor.execute.await_args_list[7].args[0]
            propose.assert_not_awaited()

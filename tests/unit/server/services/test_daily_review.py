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

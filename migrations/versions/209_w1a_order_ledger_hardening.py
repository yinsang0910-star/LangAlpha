"""Keep cumulative fills, paper offsets and pending cancellations per account."""

from alembic import op

revision = "209"
down_revision = "208"
branch_labels = None
depends_on = None

_OPEN = "'proposed', 'awaiting_approval', 'approved', 'submitted', 'deduped', 'outcome_unknown'"
_CLOSED = "'failed', 'rejected', 'denied', 'filled', 'cancelled', 'dry_run'"


def _states(keys: str, blocking: str) -> None:
    op.execute(f"""
        ALTER TABLE autopilot_order DROP CONSTRAINT autopilot_order_state_check,
            ADD CONSTRAINT autopilot_order_state_check CHECK (state IN ({blocking}, {_CLOSED}))
    """)
    op.execute("DROP INDEX uq_autopilot_order_open_side")
    op.execute(f"""
        CREATE UNIQUE INDEX uq_autopilot_order_open_side ON autopilot_order ({keys})
        WHERE state IN ({blocking})
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # account_id and trd_env are already non-null since revision 204.
    op.execute("""
        ALTER TABLE autopilot_order
            ADD COLUMN filled_at TIMESTAMPTZ,
            ADD COLUMN reconciled_at TIMESTAMPTZ,
            ADD COLUMN broker_updated_at TIMESTAMPTZ,
            ADD COLUMN dealt_avg_price NUMERIC,
            ADD COLUMN actual_fee NUMERIC,
            ADD COLUMN paper_trial_id UUID REFERENCES paper_trial(id),
            ADD COLUMN paper_recorded_qty NUMERIC NOT NULL DEFAULT 0,
            ADD COLUMN paper_recorded_value NUMERIC NOT NULL DEFAULT 0,
            ADD COLUMN paper_recorded_fees NUMERIC NOT NULL DEFAULT 0,
            ADD COLUMN multiplier NUMERIC,
            ADD COLUMN risk_basis JSONB,
            ADD COLUMN reprice_pending BOOLEAN NOT NULL DEFAULT FALSE
    """)
    op.execute("""
        UPDATE autopilot_order SET paper_recorded_qty = dealt_qty
        WHERE paper_recorded_at IS NOT NULL OR paper_skipped_at IS NOT NULL
    """)
    _states("owner_id, trd_env, account_id, symbol, side", _OPEN + ", 'cancelling'")
    op.execute(
        "CREATE INDEX idx_paper_trial_account ON paper_trial (owner_id, template, account_id) WHERE state = 'running'"
    )
    for table in ("paper_position", "paper_trade"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN multiplier NUMERIC")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "UPDATE autopilot_order SET state = 'outcome_unknown' WHERE state = 'cancelling'"
    )
    # A conflict on the old cross-account key must roll back, never drop an order.
    _states("owner_id, symbol, side", _OPEN)
    op.execute("DROP INDEX idx_paper_trial_account")
    for table in ("paper_position", "paper_trade"):
        op.execute(f"ALTER TABLE {table} DROP COLUMN multiplier")
    op.execute("""
        ALTER TABLE autopilot_order DROP COLUMN filled_at, DROP COLUMN reconciled_at,
            DROP COLUMN broker_updated_at, DROP COLUMN dealt_avg_price, DROP COLUMN actual_fee,
            DROP COLUMN paper_trial_id, DROP COLUMN paper_recorded_qty,
            DROP COLUMN paper_recorded_value, DROP COLUMN paper_recorded_fees,
            DROP COLUMN multiplier, DROP COLUMN risk_basis, DROP COLUMN reprice_pending
    """)

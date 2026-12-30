"""Record cumulative broker fills and release completed autopilot orders.

On downgrade, 204 has no equivalent terminal states. Keep the broker outcome
in error and use a non-blocking state to avoid reopening historical orders.
"""

from alembic import op

revision = "205"
down_revision = "204"
branch_labels = None
depends_on = None

_STATES_204 = """
    'proposed', 'awaiting_approval', 'approved', 'submitted',
    'deduped', 'outcome_unknown', 'failed', 'rejected', 'denied'
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"""
        ALTER TABLE autopilot_order
            ADD COLUMN IF NOT EXISTS dealt_qty NUMERIC NOT NULL DEFAULT 0,
            DROP CONSTRAINT IF EXISTS autopilot_order_state_check,
            ADD CONSTRAINT autopilot_order_state_check
                CHECK (state IN ({_STATES_204}, 'filled', 'cancelled'))
    """)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        UPDATE autopilot_order
        SET error = concat_ws(' | ', error, '205 rollback: ' || state || ', dealt_qty=' || dealt_qty),
            state = CASE WHEN state IN ('filled', 'cancelled') THEN 'failed' ELSE state END
        WHERE state IN ('filled', 'cancelled') OR dealt_qty <> 0
    """)
    op.execute(f"""
        ALTER TABLE autopilot_order
            DROP CONSTRAINT autopilot_order_state_check,
            ADD CONSTRAINT autopilot_order_state_check CHECK (state IN ({_STATES_204})),
            DROP COLUMN dealt_qty
    """)

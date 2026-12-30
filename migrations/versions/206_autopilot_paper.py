"""Dry-run preview state and paper-ledger writeback marker for autopilot.

``dry_run`` records an allowed dry-run intent without blocking later orders
(only ``BLOCKING_STATES`` and the partial unique index block, and neither
includes ``dry_run``). ``paper_recorded_at`` marks that a filled order has
already been mirrored into the paper-trial ledger, so repeated syncs never
write the same fill twice.

Rollback: dry-run rows become ``failed`` with a note in ``error`` (never
blocking), the marker column is dropped, and the 205 state check is restored.
A dropped marker means a later 206 upgrade may re-record fills that are still
``filled``; the check constraint and column are additive otherwise.

Revision ID: 206
Revises: 205
"""

from alembic import op

revision = "206"
down_revision = "205"
branch_labels = None
depends_on = None

_STATES_205 = """
    'proposed', 'awaiting_approval', 'approved', 'submitted',
    'deduped', 'outcome_unknown', 'failed', 'rejected', 'denied',
    'filled', 'cancelled'
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"""
        ALTER TABLE autopilot_order
            ADD COLUMN IF NOT EXISTS paper_recorded_at TIMESTAMPTZ,
            DROP CONSTRAINT IF EXISTS autopilot_order_state_check,
            ADD CONSTRAINT autopilot_order_state_check
                CHECK (state IN ({_STATES_205}, 'dry_run'))
    """)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        UPDATE autopilot_order
        SET error = concat_ws(' | ', error, '206 rollback: dry_run'),
            state = 'failed'
        WHERE state = 'dry_run'
    """)
    op.execute(f"""
        ALTER TABLE autopilot_order
            DROP CONSTRAINT IF EXISTS autopilot_order_state_check,
            ADD CONSTRAINT autopilot_order_state_check CHECK (state IN ({_STATES_205})),
            DROP COLUMN IF EXISTS paper_recorded_at
    """)

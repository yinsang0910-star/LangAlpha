"""Marker for a filled order whose paper-ledger writeback was skipped.

A SELL that closes a legacy holding has no open ``paper_position``; the
autopilot refuses to fabricate a trade, records ``legacy_close`` in
``error`` and sets ``paper_skipped_at`` so the order is not retried on every
sync while ``paper_recorded_at`` stays NULL.

Rollback: ``alembic downgrade 206`` drops the marker column (the older build
retries such legacy closes and marks them recorded, as before).

Revision ID: 207
Revises: 206
"""

from alembic import op

revision = "207"
down_revision = "206"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE autopilot_order "
        "ADD COLUMN IF NOT EXISTS paper_skipped_at TIMESTAMPTZ"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE autopilot_order "
        "DROP COLUMN IF EXISTS paper_skipped_at"
    )

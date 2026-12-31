"""Record fee provenance on paper rows and an optional trial benchmark.

``paper_position.fee_source`` and ``paper_trade.fee_source`` name where the
fee figure came from (``actual`` broker fill, ``estimated`` from the published
Futu schedule, ``paper`` for a simulated debit, or ``mixed`` when a round trip
combines sources). ``strategy_trial.benchmark`` is an optional benchmark code
for L1; NULL keeps the buy-and-hold same-symbol benchmark. All columns are
nullable and additive, so existing rows read unchanged.

Rollback: ``alembic downgrade 207`` drops the three columns. The previous
build ignores them.

Revision ID: 208
Revises: 207
"""

from alembic import op

revision = "208"
down_revision = "207"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE paper_position "
        "ADD COLUMN IF NOT EXISTS fee_source TEXT "
        "CHECK (fee_source IN ('actual', 'estimated', 'paper'))"
    )
    op.execute(
        "ALTER TABLE paper_trade "
        "ADD COLUMN IF NOT EXISTS fee_source TEXT "
        "CHECK (fee_source IN ('actual', 'estimated', 'paper', 'mixed'))"
    )
    op.execute(
        "ALTER TABLE strategy_trial "
        "ADD COLUMN IF NOT EXISTS benchmark TEXT"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE strategy_trial DROP COLUMN IF EXISTS benchmark")
    op.execute("ALTER TABLE paper_trade DROP COLUMN IF EXISTS fee_source")
    op.execute("ALTER TABLE paper_position DROP COLUMN IF EXISTS fee_source")

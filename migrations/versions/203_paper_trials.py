"""Migration 203: paper trial ledger (positions, closed trades).

A ``paper_trial`` is one simulated trading account/run; it may link to a
``strategy_trial`` (nullable) or stand alone. ``paper_position`` holds open and
closed positions, and every close also appends one ``paper_trade`` row with
the realized net return after fees. Every row is reached through its
``paper_trial`` owner; every read and write filters by that owner.

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 202`` drops the three tables. The previous build
reads none of them.

Revision ID: 203
Revises: 202
"""

from alembic import op

revision = "203"
down_revision = "202"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS paper_trial (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            strategy_trial_id UUID REFERENCES strategy_trial(id) ON DELETE SET NULL,
            name TEXT NOT NULL,
            template TEXT NOT NULL,
            params JSONB NOT NULL DEFAULT '{}'::jsonb,
            symbols JSONB NOT NULL DEFAULT '[]'::jsonb,
            account_id TEXT,
            state TEXT NOT NULL DEFAULT 'running' CHECK (state IN (
                'running', 'stopped', 'completed'
            )),
            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            ended_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_paper_trial_owner_state "
        "ON paper_trial (owner_id, state)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_paper_trial_strategy_trial "
        "ON paper_trial (strategy_trial_id)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS paper_position (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            paper_trial_id UUID NOT NULL
                REFERENCES paper_trial(id) ON DELETE CASCADE,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('long', 'short')),
            qty NUMERIC(28, 6) NOT NULL CHECK (qty > 0),
            entry_price NUMERIC(28, 6) NOT NULL CHECK (entry_price > 0),
            entry_time TIMESTAMPTZ NOT NULL,
            stop_price NUMERIC(28, 6),
            new_risk NUMERIC(28, 8),
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
            exit_price NUMERIC(28, 6),
            exit_time TIMESTAMPTZ,
            fees NUMERIC(28, 6) NOT NULL DEFAULT 0,
            net_return NUMERIC(28, 8),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_paper_position_trial_status "
        "ON paper_position (paper_trial_id, status)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS paper_trade (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            paper_trial_id UUID NOT NULL
                REFERENCES paper_trial(id) ON DELETE CASCADE,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('long', 'short')),
            qty NUMERIC(28, 6) NOT NULL,
            entry_price NUMERIC(28, 6) NOT NULL,
            exit_price NUMERIC(28, 6) NOT NULL,
            entry_time TIMESTAMPTZ NOT NULL,
            exit_time TIMESTAMPTZ NOT NULL,
            fees NUMERIC(28, 6) NOT NULL DEFAULT 0,
            net_return NUMERIC(28, 8) NOT NULL,
            holding_days NUMERIC(28, 4) NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT ''
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_paper_trade_trial_exit "
        "ON paper_trade (paper_trial_id, exit_time)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS paper_trade")
    op.execute("DROP TABLE IF EXISTS paper_position")
    op.execute("DROP TABLE IF EXISTS paper_trial")

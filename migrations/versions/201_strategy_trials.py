"""Migration 201: strategy trial ledger and five-layer validation runs.

Stores a strategy trial (the template, params, symbols, date range, capital
and cost assumptions), every attempt to run it through the five-layer
validation gates (``strategy_trial_run`` with per-layer results and the
overall verdict), and the experiment family a trial belongs to
(``trial_family``) so the full family -- successful and failed trials alike --
can be listed for L2 overfit statistics such as PBO.

Every row carries ``owner_id`` and every read/write filters by it. Trials
belong to one family through ``strategy_trial.family_id``; runs belong to one
trial through ``trial_id`` and are append-only. A run marked ``failed`` keeps
its error text and any partial metrics, so a failed attempt is visible beside
a completed one.

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 200`` drops the three tables. The previous build
reads none of them.

Revision ID: 201
Revises: 200
"""

from alembic import op

revision = "201"
down_revision = "200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS trial_family (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            family_key TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (owner_id, family_key)
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS strategy_trial (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            name TEXT NOT NULL,
            template TEXT NOT NULL,
            params JSONB NOT NULL DEFAULT '{}'::jsonb,
            symbols JSONB NOT NULL DEFAULT '[]'::jsonb,
            start_date DATE NOT NULL,
            end_date DATE NOT NULL,
            initial_capital NUMERIC(28, 6) NOT NULL DEFAULT 100000,
            fee_config JSONB NOT NULL DEFAULT '{}'::jsonb,
            slippage_bps DOUBLE PRECISION NOT NULL DEFAULT 0,
            impact_bps DOUBLE PRECISION NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN (
                'draft', 'backtesting', 'validated', 'paper', 'promoted',
                'rejected', 'retired'
            )),
            family_id UUID REFERENCES trial_family(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_trial_owner_state "
        "ON strategy_trial (owner_id, state)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_trial_family "
        "ON strategy_trial (family_id)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS strategy_trial_run (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            trial_id UUID NOT NULL
                REFERENCES strategy_trial(id) ON DELETE CASCADE,
            owner_id VARCHAR(255) NOT NULL,
            run_no INTEGER NOT NULL CHECK (run_no > 0),
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'completed', 'failed')),
            metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
            layers JSONB NOT NULL DEFAULT '{}'::jsonb,
            verdict JSONB NOT NULL DEFAULT '{}'::jsonb,
            error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            finished_at TIMESTAMPTZ,
            UNIQUE (trial_id, run_no)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_trial_run_trial "
        "ON strategy_trial_run (trial_id, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_trial_run_owner "
        "ON strategy_trial_run (owner_id, created_at DESC)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS strategy_trial_run")
    op.execute("DROP TABLE IF EXISTS strategy_trial")
    op.execute("DROP TABLE IF EXISTS trial_family")

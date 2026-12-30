"""Migration 204: trading autopilot runs and order intents.

``autopilot_run`` is one scheduler cycle (trigger, status running/done/failed,
summary JSONB, error). ``autopilot_order`` is one order intent produced by a
cycle (symbol, market, side BUY/SELL, qty, price, order_type, trd_env,
account_id, action enter/exit) and its state machine:
``proposed -> awaiting_approval -> approved -> submitted | deduped | outcome_unknown | failed``,
``proposed -> denied``, ``awaiting_approval -> rejected``. ``outcome_unknown`` marks a
write whose answer was lost (order may exist) and blocks the symbol until
reconciled.
``idempotency_key`` is unique and equals the order id, so the broker dedupes a
retried send for the same intent. The partial unique index
``uq_autopilot_order_open_side`` allows at most one open order per
(owner, symbol, side) in the blocking states. Every row is owner-scoped by
``owner_id``.

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 203`` drops the two tables. The previous build
reads none of them.

Revision ID: 204
Revises: 203
"""

from alembic import op

revision = "204"
down_revision = "203"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS autopilot_run (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            trigger TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL DEFAULT 'running' CHECK (status IN (
                'running', 'done', 'failed'
            )),
            summary JSONB NOT NULL DEFAULT '{}'::jsonb,
            error TEXT
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_autopilot_run_owner "
        "ON autopilot_run (owner_id, started_at DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS autopilot_order (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            run_id UUID REFERENCES autopilot_run(id) ON DELETE SET NULL,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
            qty NUMERIC(28, 6) NOT NULL CHECK (qty > 0),
            price NUMERIC(28, 6),
            order_type TEXT NOT NULL DEFAULT 'NORMAL',
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            account_id TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('enter', 'exit')),
            state TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN (
                'proposed', 'awaiting_approval', 'approved', 'submitted',
                'deduped', 'outcome_unknown', 'failed', 'rejected', 'denied'
            )),
            policy_verdict JSONB NOT NULL DEFAULT '{}'::jsonb,
            futu_order_id TEXT,
            error TEXT,
            idempotency_key TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            decided_at TIMESTAMPTZ,
            submitted_at TIMESTAMPTZ
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_autopilot_order_owner_state "
        "ON autopilot_order (owner_id, state)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_autopilot_order_owner_created "
        "ON autopilot_order (owner_id, created_at DESC)"
    )
    # One open order per (owner, symbol, side): closes the concurrent
    # check-then-create window for same-direction duplicates.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_autopilot_order_open_side "
        "ON autopilot_order (owner_id, symbol, side) WHERE state IN ("
        "'proposed', 'awaiting_approval', 'approved', 'submitted', "
        "'deduped', 'outcome_unknown')"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS autopilot_order")
    op.execute("DROP TABLE IF EXISTS autopilot_run")

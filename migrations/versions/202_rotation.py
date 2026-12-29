"""Migration 202: dynamic stock selection and rotation runs.

Stores one rotation run (the effective configuration snapshot, how many codes
were in the universe and how many scored, status and error) and its per-code
items (rank, score, factor breakdown, action enter/hold/exit/watch, reason).

Every run carries ``owner_id`` and every read/write filters by it. A run marked
``failed`` keeps its error text so a failed attempt stays visible. Items whose
code lacked data are stored with ``rank`` and ``score`` NULL and action watch
(or exit when the code is currently held).

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 201`` drops the two tables. The previous build
reads none of them.

Revision ID: 202
Revises: 201
"""

from alembic import op

revision = "202"
down_revision = "201"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS rotation_run (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            trigger TEXT NOT NULL,
            config JSONB NOT NULL DEFAULT '{}'::jsonb,
            universe_count INTEGER NOT NULL,
            ranked_count INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('done', 'failed')),
            error TEXT
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_rotation_run_owner "
        "ON rotation_run (owner_id, created_at DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS rotation_run_item (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id UUID NOT NULL
                REFERENCES rotation_run(id) ON DELETE CASCADE,
            code TEXT NOT NULL,
            rank INTEGER,
            score DOUBLE PRECISION,
            factors JSONB NOT NULL DEFAULT '{}'::jsonb,
            action TEXT NOT NULL CHECK (action IN (
                'enter', 'hold', 'exit', 'watch'
            )),
            reason TEXT NOT NULL DEFAULT '',
            UNIQUE (run_id, code)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_rotation_run_item_run "
        "ON rotation_run_item (run_id, rank)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS rotation_run_item")
    op.execute("DROP TABLE IF EXISTS rotation_run")

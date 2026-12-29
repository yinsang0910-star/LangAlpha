"""Migration 200: broker account ledger, snapshots, sync runs and recon findings.

The first storage for the account-level ledger fed by the local Futu OpenD
adapter: which accounts OpenD exposes (``broker_account``), what each account's
funds and positions were at one observation (``broker_snapshot`` and
``broker_position``), the orders read alongside them (``broker_order``), one
row per sync pass (``ledger_sync_run``), and what the consistency/reconciliation
checks noticed (``recon_finding``).

Every row carries ``owner_id``: the account owner's user id, as the server's
other owner-scoped data does. Accounts and orders are keyed with it, and every
read and write filters by it. Positions belong to a snapshot (``snapshot_id``),
so concurrent or repeated syncs never overwrite the previous observation a diff
needs; accounts and orders are upserted on their natural keys, while snapshots
and findings are append-only. Findings never block or change an order -- they
are records for a reader.

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 199`` drops the six tables. The previous build
reads none of them.

Revision ID: 200
Revises: 199
"""

from alembic import op

revision = "200"
down_revision = "199"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS broker_account (
            owner_id VARCHAR(255) NOT NULL,
            acc_id BIGINT NOT NULL,
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            acc_type TEXT,
            markets TEXT[] NOT NULL DEFAULT '{}'::text[],
            sim_acc_type TEXT,
            raw JSONB NOT NULL DEFAULT '{}'::jsonb,
            first_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (owner_id, acc_id, trd_env)
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS ledger_sync_run (
            run_id BIGSERIAL PRIMARY KEY,
            owner_id VARCHAR(255) NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'succeeded', 'partial', 'failed')),
            accounts JSONB NOT NULL DEFAULT '[]'::jsonb,
            counts JSONB NOT NULL DEFAULT '{}'::jsonb,
            errors JSONB NOT NULL DEFAULT '[]'::jsonb
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_ledger_sync_run_owner_started "
        "ON ledger_sync_run (owner_id, started_at DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS broker_snapshot (
            snapshot_id BIGSERIAL PRIMARY KEY,
            owner_id VARCHAR(255) NOT NULL,
            run_id BIGINT REFERENCES ledger_sync_run(run_id) ON DELETE SET NULL,
            acc_id BIGINT NOT NULL,
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            observed_at TIMESTAMPTZ NOT NULL,
            cash NUMERIC(28, 6),
            total_assets NUMERIC(28, 6),
            market_val NUMERIC(28, 6),
            currency TEXT,
            raw JSONB NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_broker_snapshot_owner_account "
        "ON broker_snapshot (owner_id, acc_id, trd_env, observed_at DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS broker_position (
            position_id BIGSERIAL PRIMARY KEY,
            snapshot_id BIGINT NOT NULL
                REFERENCES broker_snapshot(snapshot_id) ON DELETE CASCADE,
            owner_id VARCHAR(255) NOT NULL,
            acc_id BIGINT NOT NULL,
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            code TEXT NOT NULL,
            qty NUMERIC(28, 6) NOT NULL DEFAULT 0,
            can_sell_qty NUMERIC(28, 6),
            cost_price NUMERIC(28, 6),
            market_val NUMERIC(28, 6),
            nominal_price NUMERIC(28, 6),
            currency TEXT,
            as_of TIMESTAMPTZ NOT NULL,
            raw JSONB NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (snapshot_id, code)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_broker_position_owner_account "
        "ON broker_position (owner_id, acc_id, trd_env, as_of DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS broker_order (
            owner_id VARCHAR(255) NOT NULL,
            acc_id BIGINT NOT NULL,
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            order_id TEXT NOT NULL,
            code TEXT,
            side TEXT,
            order_type TEXT,
            qty NUMERIC(28, 6),
            price NUMERIC(28, 6),
            status TEXT,
            filled_qty NUMERIC(28, 6),
            avg_price NUMERIC(28, 6),
            created_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ,
            remark TEXT,
            idempotency_key TEXT,
            raw JSONB NOT NULL DEFAULT '{}'::jsonb,
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (owner_id, acc_id, trd_env, order_id)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_broker_order_owner_updated "
        "ON broker_order (owner_id, acc_id, trd_env, updated_at DESC)"
    )
    op.execute("""
        CREATE TABLE IF NOT EXISTS recon_finding (
            finding_id BIGSERIAL PRIMARY KEY,
            owner_id VARCHAR(255) NOT NULL,
            run_id BIGINT NOT NULL
                REFERENCES ledger_sync_run(run_id) ON DELETE CASCADE,
            acc_id BIGINT NOT NULL,
            trd_env TEXT NOT NULL CHECK (trd_env IN ('SIMULATE', 'REAL')),
            kind TEXT NOT NULL,
            severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
            detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_recon_finding_owner_run "
        "ON recon_finding (owner_id, run_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_recon_finding_owner_account "
        "ON recon_finding (owner_id, acc_id, trd_env, created_at DESC)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS recon_finding")
    op.execute("DROP TABLE IF EXISTS broker_order")
    op.execute("DROP TABLE IF EXISTS broker_position")
    op.execute("DROP TABLE IF EXISTS broker_snapshot")
    op.execute("DROP TABLE IF EXISTS ledger_sync_run")
    op.execute("DROP TABLE IF EXISTS broker_account")

"""Migration 198: the owner's private assets, versioned and effective by time.

A private asset is one of the seven kinds the owner's operating rules live
in: a principle or constitution, a selection/risk framework rule, a
parameter threshold, a strategy version, a hypothesis/prediction, a review
or case, or a private note. Only the owner's assets carry those constraints;
the prompt and the agent hold none of them.

- ``private_asset`` is the asset's head: its current status
  (``draft|candidate|active|superseded|expired|rejected``),
  ``current_version_no``, the active effective window (half-open:
  ``effective_from <= t < effective_to``), its jsonb ``scope`` for filtering
  and the ``search`` tsvector of the head version's title and body. The row
  belongs to ``owner_id`` (the single owner's user id).
- ``private_asset_version`` is append-only content: every proposal,
  approval, rejection and rollback adds a row, never edits one. ``status``
  here tracks the version itself (candidate/approved/rejected/active/
  superseded/expired), so approving a candidate promotes its content into a
  new active version number and marks the previous active version
  ``superseded``; the candidate keeps its text as ``approved``. The
  effective window lives on each approved version, which is what makes
  "as of" (point in time) reads return the version in force at that
  instant rather than the head. ``content_hash`` is the SHA-256 of the
  canonical {title, body, structured} JSON. ``evidence`` is a jsonb array.
- ``private_asset_usage`` records which decision/answer/backtest used which
  version, its context and its outcome (``used_by`` is ``kind:id``).
- ``private_asset_event`` is the audit trail: proposed, approved, rejected,
  rolled_back and so on, with an actor and a detail payload.

Proposals (including an agent's or the system's) are ``candidate`` rows and
only owner approval writes an ``active`` version. Search uses the ``simple``
text configuration over HTML-stripped text; Chinese recall is a later
concern (needs a CJK tokenizer).

Locking: new tables only, so no existing row is rewritten. ``lock_timeout``
bounds the catalog locks. Every statement may run again.

Rollback: ``alembic downgrade 197`` drops the four tables and the audit
trail with them. The previous build reads none of them.

Revision ID: 198
Revises: 197
"""

from alembic import op

revision = "198"
down_revision = "197"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE IF NOT EXISTS private_asset (
            asset_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id VARCHAR(255) NOT NULL
                REFERENCES users(user_id) ON DELETE CASCADE ON UPDATE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN (
                'principle', 'framework_rule', 'parameter_threshold',
                'strategy_version', 'hypothesis', 'review_case', 'private_note'
            )),
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN (
                'draft', 'candidate', 'active', 'superseded', 'expired', 'rejected'
            )),
            current_version_no INTEGER NOT NULL DEFAULT 1,
            created_by TEXT NOT NULL CHECK (created_by IN ('owner', 'system', 'agent')),
            effective_from TIMESTAMPTZ,
            effective_to TIMESTAMPTZ,
            scope JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            search TSVECTOR NOT NULL DEFAULT ''::tsvector,
            CONSTRAINT ck_private_asset_effective_window CHECK (
                effective_to IS NULL OR effective_from IS NULL
                OR effective_to > effective_from
            )
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_owner_status "
        "ON private_asset (owner_id, status, effective_from, effective_to)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_owner_kind "
        "ON private_asset (owner_id, kind)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_scope "
        "ON private_asset USING GIN (scope jsonb_path_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_search "
        "ON private_asset USING GIN (search)"
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS private_asset_version (
            asset_id UUID NOT NULL
                REFERENCES private_asset(asset_id) ON DELETE CASCADE,
            version_no INTEGER NOT NULL CHECK (version_no > 0),
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            structured JSONB NOT NULL DEFAULT '{}'::jsonb,
            content_hash TEXT NOT NULL,
            parent_version_no INTEGER,
            change_reason TEXT,
            evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
            status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN (
                'candidate', 'approved', 'rejected', 'active', 'superseded', 'expired'
            )),
            changed_by TEXT NOT NULL CHECK (changed_by IN ('owner', 'system', 'agent')),
            approved_by VARCHAR(255),
            approved_at TIMESTAMPTZ,
            effective_from TIMESTAMPTZ,
            effective_to TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (asset_id, version_no),
            CONSTRAINT ck_private_asset_version_window CHECK (
                effective_to IS NULL OR effective_from IS NULL
                OR effective_to >= effective_from
            )
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_version_effective "
        "ON private_asset_version (asset_id, effective_from, effective_to) "
        "WHERE approved_at IS NOT NULL"
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS private_asset_usage (
            usage_id BIGSERIAL PRIMARY KEY,
            asset_id UUID NOT NULL
                REFERENCES private_asset(asset_id) ON DELETE CASCADE,
            version_no INTEGER NOT NULL,
            used_by TEXT NOT NULL CHECK (position(':' in used_by) > 1),
            context JSONB NOT NULL DEFAULT '{}'::jsonb,
            outcome JSONB NOT NULL DEFAULT '{}'::jsonb,
            used_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            FOREIGN KEY (asset_id, version_no)
                REFERENCES private_asset_version(asset_id, version_no)
                ON DELETE CASCADE
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_usage_asset "
        "ON private_asset_usage (asset_id, version_no, used_at DESC)"
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS private_asset_event (
            event_id BIGSERIAL PRIMARY KEY,
            asset_id UUID NOT NULL
                REFERENCES private_asset(asset_id) ON DELETE CASCADE,
            event TEXT NOT NULL,
            detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            actor VARCHAR(255) NOT NULL,
            at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_private_asset_event_asset "
        "ON private_asset_event (asset_id, at DESC)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS private_asset_event")
    op.execute("DROP TABLE IF EXISTS private_asset_usage")
    op.execute("DROP TABLE IF EXISTS private_asset_version")
    op.execute("DROP TABLE IF EXISTS private_asset")

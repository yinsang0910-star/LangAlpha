"""Migration 199: the kind vocabulary a private asset may carry.

The first core named seven kinds (``framework_rule``, ``parameter_threshold``,
``review_case``, ``private_note`` beside principle, strategy_version and
hypothesis). The harness-facing names are shorter (``framework``,
``parameter``, ``review``, ``note``) and policy constraints get their own
words (``constraint``, ``policy``). Both sets are accepted; nothing in code
branches on one spelling over the other.

Rollback: ``alembic downgrade 198`` maps the added kinds back to the closest
original four (framework→framework_rule, parameter→parameter_threshold,
review→review_case, note→private_note, constraint/policy→principle) before
restoring the narrower CHECK, so no row is lost. Rows already written keep
their content; only the label moves.

Revision ID: 199
Revises: 198
"""

from alembic import op

revision = "199"
down_revision = "198"
branch_labels = None
depends_on = None

_KINDS = (
    "principle",
    "framework_rule",
    "framework",
    "parameter_threshold",
    "parameter",
    "strategy_version",
    "hypothesis",
    "review_case",
    "review",
    "private_note",
    "note",
    "constraint",
    "policy",
)
_OLD_KINDS = (
    "principle",
    "framework_rule",
    "parameter_threshold",
    "strategy_version",
    "hypothesis",
    "review_case",
    "private_note",
)
_OLD_MAP = {
    "framework": "framework_rule",
    "parameter": "parameter_threshold",
    "review": "review_case",
    "note": "private_note",
    "constraint": "principle",
    "policy": "principle",
}


def _check(values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"CHECK (kind IN ({quoted}))"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE private_asset DROP CONSTRAINT IF EXISTS private_asset_kind_check"
    )
    op.execute(
        f"ALTER TABLE private_asset ADD CONSTRAINT private_asset_kind_check {_check(_KINDS)}"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for new, old in _OLD_MAP.items():
        op.execute(f"UPDATE private_asset SET kind = '{old}' WHERE kind = '{new}'")
    op.execute(
        "ALTER TABLE private_asset DROP CONSTRAINT IF EXISTS private_asset_kind_check"
    )
    op.execute(
        f"ALTER TABLE private_asset ADD CONSTRAINT private_asset_kind_check {_check(_OLD_KINDS)}"
    )

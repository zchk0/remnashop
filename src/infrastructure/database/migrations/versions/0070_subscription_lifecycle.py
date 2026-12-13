"""Keep paid terms separate from temporary grace access."""

import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None

_DATES = (
    "term_started_at",
    "panel_created_at",
    "grace_started_at",
    "grace_until",
    "grace_ended_at",
    "expiry_disabled_at",
    "expiry_disable_warned_at",
    "expiry_disable_handled_at",
)


def upgrade() -> None:
    for name in _DATES:
        op.add_column("subscriptions", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("subscriptions", sa.Column("term_anchor_day", sa.Integer()))
    op.add_column("subscriptions", sa.Column("free_trial", sa.Boolean()))
    op.create_index(
        "ix_subscriptions_grace_until",
        "subscriptions",
        ["grace_until"],
        postgresql_where=sa.text("grace_until IS NOT NULL"),
    )
    for name in ("term_started_at", "paid_at"):
        op.add_column("transactions", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("transactions", sa.Column("added_days", sa.Integer()))
    # Preserve the report's historical revenue dates. Unpaid manual issues stay undated.
    op.execute("""UPDATE transactions
        SET paid_at=coalesce(paid_after_issue_at,fulfilled_at,created_at)
        WHERE status IN ('COMPLETED','REFUNDED') AND NOT is_test
        AND (issued_by IS NULL OR paid_after_issue_at IS NOT NULL)
        AND (pricing->>'final_amount')::numeric > 0""")
    op.create_index("ix_transactions_paid_at", "transactions", ["paid_at"])


def downgrade() -> None:
    op.drop_index("ix_transactions_paid_at", table_name="transactions")
    for name in ("added_days", "term_started_at", "paid_at"):
        op.drop_column("transactions", name)
    op.drop_index("ix_subscriptions_grace_until", table_name="subscriptions")
    for name in (*_DATES, "term_anchor_day", "free_trial"):
        op.drop_column("subscriptions", name)

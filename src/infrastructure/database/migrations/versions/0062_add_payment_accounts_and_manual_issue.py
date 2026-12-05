"""Store the payment account and audit manual issuance."""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("gateway_account", sa.String(), nullable=True))
    op.add_column("transactions", sa.Column("issued_by", sa.Integer(), nullable=True))
    op.add_column("transactions", sa.Column("issue_reason", sa.String(), nullable=True))
    op.add_column("transactions", sa.Column("issued_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "transactions", sa.Column("paid_after_issue_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "transactions", sa.Column("fulfilled_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("transactions", "fulfilled_at")
    op.drop_column("transactions", "paid_after_issue_at")
    op.drop_column("transactions", "issued_at")
    op.drop_column("transactions", "issue_reason")
    op.drop_column("transactions", "issued_by")
    op.drop_column("transactions", "gateway_account")

"""Persist YooKassa recurring consent and renewal attempts."""

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "yookassa_mandates",
        sa.Column("seed_payment_id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("payment_url", sa.String(), nullable=False),
        sa.Column("consent_version", sa.Integer(), nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_charge_at", sa.DateTime(timezone=True)),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("subscription_id", sa.Integer()),
        sa.Column("encrypted_method", sa.String()),
        sa.Column("attempt_id", sa.UUID()),
        sa.Column("attempt_started_at", sa.DateTime(timezone=True)),
        sa.Column("attempt_payment_id", sa.UUID()),
        sa.ForeignKeyConstraint(["seed_payment_id"], ["transactions.payment_id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "uq_yookassa_mandates_open_user",
        "yookassa_mandates",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("cancelled_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("yookassa_mandates")

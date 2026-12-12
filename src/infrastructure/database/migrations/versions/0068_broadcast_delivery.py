import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE broadcast_status ADD VALUE IF NOT EXISTS 'DRAFT'")
    op.execute("ALTER TYPE broadcast_status ADD VALUE IF NOT EXISTS 'SCHEDULED'")
    op.add_column("broadcasts", sa.Column("plan_id", sa.Integer()))
    op.add_column(
        "broadcasts",
        sa.Column(
            "excluded_telegram_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column("broadcasts", sa.Column("exclude_registered_older_than_days", sa.Integer()))
    op.add_column("broadcasts", sa.Column("scheduled_at", sa.DateTime(timezone=True)))
    op.add_column(
        "broadcasts", sa.Column("channel", sa.String(16), nullable=False, server_default="TELEGRAM")
    )
    op.add_column("broadcasts", sa.Column("channel_id", sa.BigInteger()))
    op.add_column("broadcasts", sa.Column("channel_message_id", sa.BigInteger()))
    op.add_column("broadcasts", sa.Column("email_subject", sa.String(160)))
    op.create_index(
        "ix_broadcasts_scheduled_at",
        "broadcasts",
        ["scheduled_at"],
        postgresql_where=sa.text("scheduled_at IS NOT NULL"),
    )
    op.create_table(
        "broadcast_recipient_deliveries",
        sa.Column("campaign_id", sa.UUID(), primary_key=True),
        sa.Column("channel", sa.String(16), primary_key=True),
        sa.Column("recipient_id", sa.BigInteger(), primary_key=True),
    )


def downgrade() -> None:
    op.execute(
        "UPDATE broadcasts SET status = 'CANCELED' "
        "WHERE status IN ('DRAFT', 'SCHEDULED') "
        "OR (status = 'PROCESSING' AND (scheduled_at IS NOT NULL OR channel != 'TELEGRAM'))"
    )
    op.drop_table("broadcast_recipient_deliveries")
    op.drop_index("ix_broadcasts_scheduled_at", table_name="broadcasts")
    for column in (
        "email_subject",
        "channel_message_id",
        "channel_id",
        "channel",
        "scheduled_at",
        "exclude_registered_older_than_days",
        "excluded_telegram_ids",
        "plan_id",
    ):
        op.drop_column("broadcasts", column)

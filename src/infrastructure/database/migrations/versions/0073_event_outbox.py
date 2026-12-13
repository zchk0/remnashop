"""Durable payment delivery and event history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def _identity() -> list[sa.Column]:
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "event_outbox",
        *_identity(),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("kind", "source_id", name="uq_event_outbox_source"),
    )
    op.create_index("ix_event_outbox_due", "event_outbox", ["status", "due_at"])
    op.create_table(
        "event_log",
        *_identity(),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String()),
    )
    op.create_index("ix_event_log_source", "event_log", ["source_id", "id"])
    op.create_index("ix_event_log_created", "event_log", ["created_at"])


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT FROM event_outbox WHERE status NOT IN ('done','skipped'))
      THEN RAISE EXCEPTION 'Resolve outstanding deliveries before reverting 0073'; END IF;
    END $$""")
    op.drop_table("event_log")
    op.drop_table("event_outbox")

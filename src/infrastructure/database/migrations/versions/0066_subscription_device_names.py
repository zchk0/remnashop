"""Store display names for a subscription's existing panel devices."""

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subscription_device_names",
        sa.Column("subscription_id", sa.Integer(), nullable=False),
        sa.Column("hwid", sa.Text(), nullable=False),
        sa.Column("name", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(["subscription_id"], ["subscriptions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("subscription_id", "hwid"),
    )


def downgrade() -> None:
    op.drop_table("subscription_device_names")

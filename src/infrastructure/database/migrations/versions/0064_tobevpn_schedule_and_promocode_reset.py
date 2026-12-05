"""Schedule ToBeVPN notifications and allow promo codes to reset traffic."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tobevpn_notifications", sa.Column("scheduled_delivery", JSONB, nullable=True))
    op.add_column(
        "promocodes",
        sa.Column("reset_traffic", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("promocodes", "reset_traffic")
    op.drop_column("tobevpn_notifications", "scheduled_delivery")

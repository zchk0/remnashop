"""Registration channels and identity of an automatic block."""

import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for channel in ("allow_bot", "allow_webcabinet"):
        op.add_column(
            "ad_links", sa.Column(channel, sa.Boolean(), nullable=False, server_default=sa.true())
        )
    op.add_column("users", sa.Column("source_block_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "source_block_id")
    op.drop_column("ad_links", "allow_webcabinet")
    op.drop_column("ad_links", "allow_bot")

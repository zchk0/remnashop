"""Keep legacy plans tied to their sale status until renewal is configured."""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("plans", sa.Column("renewal_enabled", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("plans", "renewal_enabled")

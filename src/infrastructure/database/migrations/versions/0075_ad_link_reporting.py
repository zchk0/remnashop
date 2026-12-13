"""Campaign costs and first registration channel. Keep existing codes and attribution."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("ad_link_channel", sa.String(16), nullable=True))
    currency = postgresql.ENUM(name="currency", create_type=False)
    for name, kind, default in (
        ("cost", sa.Numeric(14, 2), "0"),
        ("cost_currency", currency, "RUB"),
        ("revenue_share_percent", sa.Numeric(5, 2), "0"),
    ):
        op.add_column("ad_links", sa.Column(name, kind, nullable=False, server_default=default))
    op.create_check_constraint("ad_cost_nonnegative", "ad_links", "cost >= 0")
    op.create_check_constraint(
        "ad_share_range", "ad_links", "revenue_share_percent BETWEEN 0 AND 100"
    )


def downgrade() -> None:
    op.drop_column("ad_links", "revenue_share_percent")
    op.drop_column("ad_links", "cost_currency")
    op.drop_column("ad_links", "cost")
    op.drop_column("users", "ad_link_channel")

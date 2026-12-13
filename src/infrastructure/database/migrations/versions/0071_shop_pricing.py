"""Associate purchased terms with their subscription and retain granted add-ons."""

import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("addon_devices", "addon_traffic"):
        op.add_column("subscriptions", sa.Column(name, sa.Integer()))
    op.add_column("transactions", sa.Column("issued_subscription_id", sa.Integer()))
    op.create_index(
        "ix_transactions_issued_subscription", "transactions", ["issued_subscription_id"]
    )
    op.create_index("ix_transactions_buyer_time", "transactions", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_transactions_buyer_time", table_name="transactions")
    op.drop_index("ix_transactions_issued_subscription", table_name="transactions")
    op.drop_column("transactions", "issued_subscription_id")
    for name in ("addon_devices", "addon_traffic"):
        op.drop_column("subscriptions", name)

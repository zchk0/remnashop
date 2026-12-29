from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "9004"
down_revision: Union[str, None] = "9003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "promocodes", sa.Column("min_purchase_duration_days", sa.Integer(), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_promocodes_min_purchase_duration_days"),
        "promocodes",
        "min_purchase_duration_days IS NULL OR "
        "(reward_type = 'PURCHASE_DISCOUNT' AND min_purchase_duration_days > 0)",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_promocodes_min_purchase_duration_days"), "promocodes", type_="check"
    )
    op.drop_column("promocodes", "min_purchase_duration_days")

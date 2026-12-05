"""Seed the 2026 yearly rewards and persist their recipients."""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("promocodes", sa.Column("yearly_reward_key", sa.String(32), nullable=True))
    op.create_unique_constraint(
        "uq_promocodes_yearly_reward_key", "promocodes", ["yearly_reward_key"]
    )
    op.create_table(
        "yearly_reward_grants",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("campaign_year", sa.Integer(), nullable=False),
        sa.Column("promocode_id", sa.Integer(), nullable=False),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("user_id", "campaign_year"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["promocode_id"], ["promocodes.id"], ondelete="RESTRICT"),
    )
    op.create_index(
        "ix_yearly_reward_grants_promocode_id", "yearly_reward_grants", ["promocode_id"]
    )

    # These six names are reserved for the campaign, including any pre-created codes.
    op.execute("""
        INSERT INTO promocodes (
            code, yearly_reward_key, reward_type, reward, availability, expires_at,
            is_active, is_reusable, reset_traffic
        )
        SELECT code, code, 'DURATION'::promocode_reward_type, days,
               'ALL'::promocode_availability, TIMESTAMPTZ '2027-01-31 17:00:00+00',
               true, false, true
        FROM (VALUES
            ('NY26-BIG-THANKS', 21),
            ('NY26-THANKS', 14),
            ('NY26-FRIENDS', 14),
            ('NY26-RENEW', 10),
            ('NY26-LOYAL', 7),
            ('NY26-GIFT', 3)
        ) AS gifts(code, days)
        WHERE true
        ON CONFLICT (code) DO UPDATE SET
            yearly_reward_key = EXCLUDED.yearly_reward_key,
            reward_type = EXCLUDED.reward_type,
            reward = EXCLUDED.reward,
            availability = EXCLUDED.availability,
            expires_at = EXCLUDED.expires_at,
            is_active = EXCLUDED.is_active,
            is_reusable = EXCLUDED.is_reusable,
            reset_traffic = EXCLUDED.reset_traffic,
            plan_snapshot = NULL,
            max_activations = NULL,
            deleted_at = NULL
    """)


def downgrade() -> None:
    # Preserve activation history while preventing unrestricted use on older code.
    op.execute("""
        UPDATE promocodes
        SET is_active = false, deleted_at = COALESCE(deleted_at, now())
        WHERE yearly_reward_key IS NOT NULL
    """)
    op.drop_table("yearly_reward_grants")
    op.drop_constraint("uq_promocodes_yearly_reward_key", "promocodes", type_="unique")
    op.drop_column("promocodes", "yearly_reward_key")

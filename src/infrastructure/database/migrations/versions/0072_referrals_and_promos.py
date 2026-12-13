"""Promocode targeting, advertising, referral history and bonus days."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for label in ("ALLOWED", "ONE_PURCHASE"):
        op.execute(f"ALTER TYPE promocode_availability ADD VALUE IF NOT EXISTS '{label}'")
    op.execute("ALTER TYPE referral_level ADD VALUE IF NOT EXISTS 'THIRD'")
    op.add_column(
        "promocodes",
        sa.Column("allowed_user_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "promocodes",
        sa.Column("prior_customers_only", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "ad_links",
        sa.Column(
            "promocode_id", sa.Integer(), sa.ForeignKey("promocodes.id", ondelete="SET NULL")
        ),
    )
    op.add_column("referrals", sa.Column("detached_at", sa.DateTime(timezone=True)))
    op.drop_index("ix_referrals_referred_id", table_name="referrals")
    op.create_index(
        "ix_referrals_referred_id",
        "referrals",
        ["referred_id"],
        unique=True,
        postgresql_where=sa.text("detached_at IS NULL"),
    )
    op.add_column(
        "referral_rewards",
        sa.Column("banked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("referral_rewards", sa.Column("payment_id", sa.Uuid()))
    op.create_index(
        "ix_reward_payment_user", "referral_rewards", ["payment_id", "user_id"], unique=True
    )
    op.add_column("referral_rewards", sa.Column("payment_level", sa.SmallInteger()))
    op.create_index(
        "ix_reward_payment_level", "referral_rewards", ["payment_id", "payment_level"], unique=True
    )
    op.create_table(
        "bonus_withdrawals",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("subscription_id", sa.Integer(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        *(
            sa.Column(key, sa.DateTime(timezone=True), nullable=key == "completed_at")
            for key in ("previous_expiry", "target_expiry", "created_at", "completed_at")
        ),
    )


def downgrade() -> None:
    # Never reattach archived links, expose private codes or discard a day balance on rollback.
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT FROM referrals WHERE detached_at IS NOT NULL OR level::text='THIRD')
      OR EXISTS(SELECT FROM promocodes WHERE availability::text IN ('ALLOWED','ONE_PURCHASE')
                OR prior_customers_only)
      OR EXISTS(SELECT FROM referral_rewards WHERE banked OR payment_id IS NOT NULL)
      OR EXISTS(SELECT FROM ad_links WHERE promocode_id IS NOT NULL)
      OR EXISTS(SELECT FROM bonus_withdrawals)
      OR EXISTS(SELECT FROM settings WHERE referral->>'level'='3' OR referral->>'bank_days'='true')
      THEN RAISE EXCEPTION '0072 in use. Restore the pre-upgrade backup instead.'; END IF;
    END $$""")
    op.drop_table("bonus_withdrawals")
    op.drop_index("ix_reward_payment_level", table_name="referral_rewards")
    op.drop_column("referral_rewards", "payment_level")
    op.drop_index("ix_reward_payment_user", table_name="referral_rewards")
    op.drop_column("referral_rewards", "payment_id")
    op.drop_column("referral_rewards", "banked")
    op.drop_index("ix_referrals_referred_id", table_name="referrals")
    op.create_index("ix_referrals_referred_id", "referrals", ["referred_id"], unique=True)
    op.drop_column("referrals", "detached_at")
    op.drop_column("ad_links", "promocode_id")
    op.drop_column("promocodes", "prior_customers_only")
    op.drop_column("promocodes", "allowed_user_ids")
    # PostgreSQL keeps unused enum values. No row above may still contain them.

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, Integer, SmallInteger, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import ReferralLevel, ReferralRewardType

from .base import BaseSql
from .timestamp import TimestampMixin
from .user import User


class Referral(BaseSql, TimestampMixin):
    __tablename__ = "referrals"
    __table_args__ = (
        Index(
            "ix_referrals_referred_id",
            "referred_id",
            unique=True,
            postgresql_where=text("detached_at IS NULL"),
        ),
    )
    detached_at: Mapped[datetime | None]

    id: Mapped[int] = mapped_column(primary_key=True)
    referrer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    referred_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
    )

    level: Mapped[ReferralLevel]

    referrer: Mapped["User"] = relationship(
        lazy="selectin",
        foreign_keys=[referrer_id],
    )
    referred: Mapped["User"] = relationship(
        lazy="selectin",
        foreign_keys=[referred_id],
    )
    rewards: Mapped[list["ReferralReward"]] = relationship(
        back_populates="referral",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class ReferralReward(BaseSql, TimestampMixin):
    __tablename__ = "referral_rewards"

    id: Mapped[int] = mapped_column(primary_key=True)
    referral_id: Mapped[int] = mapped_column(
        ForeignKey("referrals.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )

    type: Mapped[ReferralRewardType]
    amount: Mapped[int]
    is_issued: Mapped[bool]
    payment_id: Mapped[UUID | None]
    banked: Mapped[bool] = mapped_column(server_default=text("false"))
    payment_level: Mapped[int | None] = mapped_column(SmallInteger)
    __table_args__ = (
        Index("ix_reward_payment_user", "payment_id", "user_id", unique=True),
        Index("ix_reward_payment_level", "payment_id", "payment_level", unique=True),
    )

    referral: Mapped["Referral"] = relationship(
        back_populates="rewards",
        lazy="selectin",
        foreign_keys=[referral_id],
    )

    user: Mapped["User"] = relationship(lazy="selectin", foreign_keys=[user_id])


class BonusWithdrawal(BaseSql):
    __tablename__ = "bonus_withdrawals"
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subscription_id: Mapped[int]
    days: Mapped[int]
    previous_expiry: Mapped[datetime]
    target_expiry: Mapped[datetime]
    created_at: Mapped[datetime]
    completed_at: Mapped[datetime | None]

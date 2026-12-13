from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import SubscriptionStatus

from .base import BaseSql
from .timestamp import TimestampMixin
from .user import User


class Subscription(BaseSql, TimestampMixin):
    __tablename__ = "subscriptions"
    __table_args__ = (Index("ix_subscriptions_status_expire_at", "status", "expire_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_remna_id: Mapped[Optional[UUID]] = mapped_column(index=True)
    panel_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )

    status: Mapped[SubscriptionStatus] = mapped_column(index=True)
    is_trial: Mapped[bool]
    disabled_by_channel_leave: Mapped[bool] = mapped_column(default=False, server_default="false")

    free_trial: Mapped[bool | None]
    term_anchor_day: Mapped[int | None]
    term_started_at: Mapped[datetime | None]
    panel_created_at: Mapped[datetime | None]
    grace_started_at: Mapped[datetime | None]
    addon_devices: Mapped[int | None]
    addon_traffic: Mapped[int | None]
    grace_until: Mapped[datetime | None]
    grace_ended_at: Mapped[datetime | None]
    expiry_disabled_at: Mapped[datetime | None]
    expiry_disable_warned_at: Mapped[datetime | None]
    expiry_disable_handled_at: Mapped[datetime | None]

    traffic_limit: Mapped[int] = mapped_column(BigInteger)
    device_limit: Mapped[int]
    traffic_limit_strategy: Mapped[TrafficLimitStrategy]

    tag: Mapped[Optional[str]]

    internal_squads: Mapped[list[UUID]]
    external_squad: Mapped[Optional[UUID]]

    expire_at: Mapped[datetime] = mapped_column(index=True)
    url: Mapped[str]

    plan_snapshot: Mapped[dict[str, Any]]
    device_single_reset_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    device_all_reset_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    link_reset_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped["User"] = relationship(foreign_keys=[user_id])


class SubscriptionDeviceName(BaseSql):
    __tablename__ = "subscription_device_names"

    subscription_id: Mapped[int] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"), primary_key=True
    )
    hwid: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(String(32))

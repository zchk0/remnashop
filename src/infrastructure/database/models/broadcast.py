from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import BigInteger, Enum, ForeignKey, Index, Integer, String, text, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import (
    BroadcastAudience,
    BroadcastChannel,
    BroadcastMessageStatus,
    BroadcastStatus,
)

from .base import BaseSql
from .timestamp import TimestampMixin


class Broadcast(BaseSql, TimestampMixin):
    __tablename__ = "broadcasts"
    __table_args__ = (
        Index(
            "ix_broadcasts_scheduled_at",
            "scheduled_at",
            postgresql_where=text("scheduled_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(unique=True)
    campaign_id: Mapped[UUID] = mapped_column(index=True)
    exclude_delivered: Mapped[bool] = mapped_column(default=True, server_default=true())

    status: Mapped[BroadcastStatus] = mapped_column(index=True)
    audience: Mapped[BroadcastAudience]
    plan_id: Mapped[int | None]
    excluded_telegram_ids: Mapped[list[int]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    exclude_registered_older_than_days: Mapped[int | None]
    scheduled_at: Mapped[datetime | None]
    channel: Mapped[BroadcastChannel] = mapped_column(
        Enum(BroadcastChannel, native_enum=False, length=16),
        default=BroadcastChannel.TELEGRAM,
        server_default="TELEGRAM",
    )
    channel_id: Mapped[int | None] = mapped_column(BigInteger)
    channel_message_id: Mapped[int | None] = mapped_column(BigInteger)
    email_subject: Mapped[str | None] = mapped_column(String(160))

    total_count: Mapped[int]
    success_count: Mapped[int]
    failed_count: Mapped[int]

    payload: Mapped[dict[str, Any]]

    messages: Mapped[list["BroadcastMessage"]] = relationship(
        back_populates="broadcast",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class BroadcastMessage(BaseSql):
    __tablename__ = "broadcast_messages"
    __table_args__ = (Index("ix_broadcast_messages_broadcast_id_status", "broadcast_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    broadcast_id: Mapped[int] = mapped_column(
        ForeignKey("broadcasts.id", ondelete="CASCADE"),
        index=True,
    )

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    # Telegram chat ID used for message delivery; nullable for web-only users
    user_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger)

    status: Mapped[BroadcastMessageStatus] = mapped_column(index=True)

    broadcast: Mapped["Broadcast"] = relationship(back_populates="messages")


class BroadcastDelivery(BaseSql):
    """Receipts persist while any broadcast in the campaign remains repeatable."""

    __tablename__ = "broadcast_deliveries"

    campaign_id: Mapped[UUID] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)


class BroadcastRecipientDelivery(BaseSql):
    __tablename__ = "broadcast_recipient_deliveries"

    campaign_id: Mapped[UUID] = mapped_column(primary_key=True)
    channel: Mapped[BroadcastChannel] = mapped_column(
        Enum(BroadcastChannel, native_enum=False, length=16), primary_key=True
    )
    recipient_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

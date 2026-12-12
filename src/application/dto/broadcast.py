from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import UUID

from src.core.enums import (
    BroadcastAudience,
    BroadcastChannel,
    BroadcastMessageStatus,
    BroadcastStatus,
)

from .base import BaseDto, TimestampMixin, TrackableMixin
from .message_payload import MessagePayloadDto


@dataclass(kw_only=True)
class BroadcastDto(BaseDto, TrackableMixin, TimestampMixin):
    task_id: UUID

    status: BroadcastStatus
    audience: BroadcastAudience

    total_count: int = 0
    success_count: int = 0
    failed_count: int = 0

    payload: MessagePayloadDto
    campaign_id: Optional[UUID] = None
    exclude_delivered: bool = True
    plan_id: int | None = None
    excluded_telegram_ids: list[int] = field(default_factory=list)
    exclude_registered_older_than_days: int | None = None
    scheduled_at: datetime | None = None
    channel: BroadcastChannel = BroadcastChannel.TELEGRAM
    channel_id: int | None = None
    channel_message_id: int | None = None
    email_subject: str | None = None

    messages: list["BroadcastMessageDto"] = field(default_factory=list)


@dataclass(kw_only=True)
class BroadcastMessageDto(BaseDto, TrackableMixin):
    user_id: int
    user_telegram_id: Optional[int] = None  # Telegram chat ID; None for web-only users
    message_id: Optional[int] = None

    status: BroadcastMessageStatus

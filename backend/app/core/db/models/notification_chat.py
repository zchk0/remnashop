from typing import Optional

from sqlalchemy import BigInteger, String, Text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import BaseSql
from app.core.db.timestamp import TimestampMixin


class NotificationChat(BaseSql, TimestampMixin):
    __tablename__ = "notification_chats"

    # ENUM: NotificationGroup
    group: Mapped[str] = mapped_column(String(32), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    chat_title: Mapped[str] = mapped_column(String(255))
    topic_id: Mapped[Optional[int]] = mapped_column()
    also_personal: Mapped[bool] = mapped_column(default=False, server_default="false")
    # the types that stay out of the chat, so one added to the group later goes there
    disabled_event_types: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")

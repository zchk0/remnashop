from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import BaseSql


class OutboxEntry(BaseSql):
    __tablename__ = "event_outbox"
    __table_args__ = (
        UniqueConstraint("kind", "source_id", name="uq_event_outbox_source"),
        Index("ix_event_outbox_due", "status", "due_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str]
    source_id: Mapped[UUID]
    user_id: Mapped[int]
    payload: Mapped[dict[str, Any]]
    status: Mapped[str]
    attempts: Mapped[int]
    due_at: Mapped[datetime]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class EventLog(BaseSql):
    __tablename__ = "event_log"
    __table_args__ = (
        Index("ix_event_log_source", "source_id", "id"),
        Index("ix_event_log_created", "created_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str]
    source_id: Mapped[UUID]
    user_id: Mapped[int]
    status: Mapped[str]
    attempt: Mapped[int]
    reason: Mapped[str | None]
    created_at: Mapped[datetime]

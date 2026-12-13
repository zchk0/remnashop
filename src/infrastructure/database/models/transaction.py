from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import ForeignKey, Index, Integer
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus

from .base import BaseSql
from .timestamp import TimestampMixin
from .user import User


class Transaction(BaseSql, TimestampMixin):
    __tablename__ = "transactions"
    __table_args__ = (
        Index("ix_transactions_created_at_id", "created_at", "id"),
        Index("ix_transactions_status_created_at", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(index=True, unique=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )

    status: Mapped[TransactionStatus] = mapped_column(index=True)
    is_test: Mapped[bool]

    purchase_type: Mapped[PurchaseType]
    gateway_type: Mapped[PaymentGatewayType]
    gateway_display_name: Mapped[Optional[str]]
    payment_method: Mapped[Optional[str]]
    provider_payment_id: Mapped[Optional[str]]
    gateway_account: Mapped[str | None]
    issued_by: Mapped[int | None]
    issue_reason: Mapped[str | None]
    issued_at: Mapped[datetime | None]
    paid_after_issue_at: Mapped[datetime | None]
    fulfilled_at: Mapped[datetime | None]
    paid_at: Mapped[datetime | None]
    term_started_at: Mapped[datetime | None]
    issued_subscription_id: Mapped[int | None]
    added_days: Mapped[int | None]

    pricing: Mapped[dict[str, Any]]
    currency: Mapped[Currency]
    plan_snapshot: Mapped[dict[str, Any]]

    user: Mapped["User"] = relationship(foreign_keys=[user_id])

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import BaseSql


class YooKassaMandate(BaseSql):
    __tablename__ = "yookassa_mandates"
    __table_args__ = (
        Index(
            "uq_yookassa_mandates_open_user",
            "user_id",
            unique=True,
            postgresql_where=text("cancelled_at IS NULL"),
        ),
    )

    seed_payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("transactions.payment_id"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    payment_url: Mapped[str]
    consent_version: Mapped[int]
    consented_at: Mapped[datetime]
    next_charge_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    subscription_id: Mapped[int | None]
    encrypted_method: Mapped[str | None]
    attempt_id: Mapped[UUID | None]
    attempt_started_at: Mapped[datetime | None]
    attempt_payment_id: Mapped[UUID | None]

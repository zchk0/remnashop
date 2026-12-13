from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.enums import (
    PromocodeActivationEventStatus,
    PromocodeActivationStatus,
    PromocodeAvailability,
    PromocodeRemoteAction,
    PromocodeRewardType,
)

from .base import BaseSql
from .timestamp import TimestampMixin


class Promocode(BaseSql, TimestampMixin):
    __tablename__ = "promocodes"
    __table_args__ = (
        UniqueConstraint("yearly_reward_key", name="uq_promocodes_yearly_reward_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True, index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    reward_type: Mapped[PromocodeRewardType]
    reward: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    plan_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB, nullable=True)

    availability: Mapped[PromocodeAvailability]
    allowed_user_ids: Mapped[list[int]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    prior_customers_only: Mapped[bool] = mapped_column(server_default=text("false"))

    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    max_activations: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_reusable: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    reset_traffic: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    yearly_reward_key: Mapped[str | None] = mapped_column(String(32))

    activations: Mapped[list["PromocodeActivation"]] = relationship(
        back_populates="promocode",
        lazy="noload",
        passive_deletes=True,
    )


class YearlyRewardGrant(BaseSql):
    __tablename__ = "yearly_reward_grants"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    campaign_year: Mapped[int] = mapped_column(primary_key=True)
    promocode_id: Mapped[int] = mapped_column(
        ForeignKey("promocodes.id", ondelete="RESTRICT"), index=True
    )
    issued_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class PromocodeActivation(BaseSql):
    __tablename__ = "promocode_activations"
    __table_args__ = (
        Index(
            "ix_promocode_activations_request_id",
            "request_id",
            unique=True,
            postgresql_where=text("request_id IS NOT NULL"),
        ),
        Index(
            "uq_promocode_activations_pending_user",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'FAILED', 'REQUIRES_REVIEW')"),
        ),
        Index("ix_promocode_activations_retry_due", "status", "next_retry_at"),
        Index(
            "ix_promocode_activations_event_due",
            "event_status",
            "event_next_retry_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    promocode_id: Mapped[int] = mapped_column(
        ForeignKey("promocodes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    activated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("timezone('UTC', now())"),
    )
    code_snapshot: Mapped[str]
    reward_type_snapshot: Mapped[PromocodeRewardType]
    reward_snapshot: Mapped[Optional[int]] = mapped_column(Integer)
    plan_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB)
    request_id: Mapped[Optional[UUID]]
    status: Mapped[PromocodeActivationStatus] = mapped_column(
        Enum(PromocodeActivationStatus, native_enum=False, length=16),
        nullable=False,
        default=PromocodeActivationStatus.APPLIED,
        server_default=PromocodeActivationStatus.APPLIED.value,
        index=True,
    )
    remote_action: Mapped[PromocodeRemoteAction] = mapped_column(
        Enum(PromocodeRemoteAction, native_enum=False, length=32),
        nullable=False,
        default=PromocodeRemoteAction.NONE,
        server_default=PromocodeRemoteAction.NONE.value,
    )
    target_remna_id: Mapped[Optional[UUID]] = mapped_column(index=True)
    target_panel_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, index=True)
    target_subscription_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="SET NULL"), index=True
    )
    target_short_uuid: Mapped[Optional[str]] = mapped_column(String(32))
    reset_traffic: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    event_status: Mapped[Optional[PromocodeActivationEventStatus]] = mapped_column(
        Enum(PromocodeActivationEventStatus, native_enum=False, length=16)
    )
    event_attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    event_next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    event_last_error: Mapped[Optional[str]] = mapped_column(Text)
    event_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    promocode: Mapped["Promocode"] = relationship(back_populates="activations")

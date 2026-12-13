from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional, Self
from uuid import UUID

from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus

from .base import BaseDto, TimestampMixin, TrackableMixin
from .plan import PlanSnapshotDto


@dataclass(kw_only=True)
class PriceDetailsDto(TrackableMixin):
    original_amount: Decimal
    discount_percent: int
    final_amount: Decimal
    plan_amount: Decimal | None = None
    plan_discount_percent: int = 0
    discount_source: str = "legacy"
    change_credit: Decimal = Decimal(0)
    credit_days: int = 0
    credit_from: int | None = None
    customer_markup: int = 0
    method_markup_percent: Decimal = Decimal(0)

    @property
    def is_free(self) -> bool:
        return self.final_amount == 0

    @property
    def amount_for_plan(self) -> Decimal:
        return self.final_amount if self.plan_amount is None else self.plan_amount

    @property
    def method_markup_amount(self) -> Decimal:
        return self.final_amount - self.amount_for_plan

    @classmethod
    def test(cls) -> Self:
        return cls(
            original_amount=Decimal(2),
            discount_percent=0,
            final_amount=Decimal(2),
        )


@dataclass(kw_only=True)
class TransactionDto(BaseDto, TrackableMixin, TimestampMixin):
    payment_id: UUID
    user_id: int

    status: TransactionStatus
    is_test: bool = False

    purchase_type: PurchaseType
    gateway_type: PaymentGatewayType
    gateway_display_name: Optional[str] = None
    payment_method: Optional[str] = None
    provider_payment_id: Optional[str] = None
    gateway_account: str | None = None
    issued_by: int | None = None
    issue_reason: str | None = None
    issued_at: datetime | None = None
    paid_after_issue_at: datetime | None = None
    fulfilled_at: datetime | None = None
    paid_at: datetime | None = None
    term_started_at: datetime | None = None
    issued_subscription_id: int | None = None
    added_days: int | None = None

    pricing: "PriceDetailsDto"
    currency: Currency
    plan_snapshot: "PlanSnapshotDto"

    @property
    def is_completed(self) -> bool:
        return self.status == TransactionStatus.COMPLETED

    @property
    def is_platega_one_time_payment(self) -> bool:
        return (
            self.gateway_type == PaymentGatewayType.PLATEGA
            and self.payment_method != "6"
            and not self.pricing.is_free
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in (TransactionStatus.COMPLETED, TransactionStatus.CANCELED)

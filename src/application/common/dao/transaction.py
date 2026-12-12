from datetime import datetime
from typing import Iterable, Mapping, Optional, Protocol, runtime_checkable
from uuid import UUID

from src.application.dto import GatewayStatsDto, PlanIncomeDto, TransactionDto, UserPaymentStatsDto
from src.core.constants import DEFAULT_PAYMENT_TIMEOUT_MINUTES
from src.core.enums import PaymentGatewayType, TransactionStatus


@runtime_checkable
class TransactionDao(Protocol):
    async def check_additional_capacity(self, user_id: int, limit: int) -> bool: ...

    async def create(self, transaction: TransactionDto) -> TransactionDto: ...

    async def update(self, transaction: TransactionDto) -> Optional[TransactionDto]: ...

    async def get_by_payment_id(self, payment_id: UUID) -> Optional[TransactionDto]: ...

    async def get_by_user(self, user_id: int) -> list[TransactionDto]: ...

    async def has_paid_subscription(
        self, user_id: int, subscription_id: int, plan_id: int, subscription_created_at: datetime
    ) -> bool: ...

    async def get_all(self, limit: int = 100, offset: int = 0) -> list[TransactionDto]: ...

    async def list_valutix_order_refs(
        self,
        created_from: datetime,
        created_until: datetime,
        after_id: int,
        limit: int,
    ) -> list[tuple[int, UUID, datetime]]: ...

    async def get_by_status(self, status: TransactionStatus) -> list[TransactionDto]: ...

    async def update_status(
        self,
        payment_id: UUID,
        status: TransactionStatus,
    ) -> Optional[TransactionDto]: ...

    async def transition_status(
        self,
        payment_id: UUID,
        new_status: TransactionStatus,
        allowed_current: Iterable[TransactionStatus],
    ) -> Optional[TransactionDto]: ...

    async def exists(self, payment_id: UUID) -> bool: ...

    async def record_payment_after_issue(
        self, payment_id: UUID, provider_payment_id: str | None
    ) -> None: ...

    async def list_expired_pending(
        self,
        gateway_type: PaymentGatewayType | Iterable[PaymentGatewayType],
        minutes: int = DEFAULT_PAYMENT_TIMEOUT_MINUTES,
    ) -> list[TransactionDto]: ...

    async def cancel_old(
        self,
        minutes: int = DEFAULT_PAYMENT_TIMEOUT_MINUTES,
        *,
        gateway_timeouts: Optional[Mapping[PaymentGatewayType, int]] = None,
        excluded_gateway: PaymentGatewayType | None = None,
        excluded_gateways: Iterable[PaymentGatewayType] = (),
    ) -> int: ...

    async def count(self) -> int: ...

    async def count_paying_users(self) -> int: ...

    async def count_total(self) -> int: ...

    async def count_completed(self) -> int: ...

    async def count_free(self) -> int: ...

    async def get_gateway_stats(self) -> list[GatewayStatsDto]: ...

    async def get_plan_income(self) -> list[PlanIncomeDto]: ...

    async def get_recent_pending(
        self,
        user_id: int,
        plan_id: int,
        duration_days: int,
        gateway_type: PaymentGatewayType,
    ) -> Optional[TransactionDto]: ...

    async def get_user_payment_stats(
        self,
        user_id: int,
    ) -> tuple[Optional[datetime], list[UserPaymentStatsDto]]: ...

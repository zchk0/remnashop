from datetime import datetime, timedelta
from decimal import Decimal
from typing import Iterable, Mapping, Optional, cast
from uuid import UUID

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import Numeric, Select, SQLColumnExpression, and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import TransactionDao
from src.application.dto import GatewayStatsDto, PlanIncomeDto, TransactionDto, UserPaymentStatsDto
from src.core.constants import DEFAULT_PAYMENT_TIMEOUT_MINUTES
from src.core.enums import (
    PaymentGatewayType,
    PromocodeActivationStatus,
    PromocodeRewardType,
    PurchaseType,
    SubscriptionStatus,
    TransactionStatus,
)
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import PromocodeActivation, Subscription, Transaction, User

from .settings import get_shop_zone

# Legacy orders predate fulfilled_at. A manual issue earns revenue only on payment.
RECEIVED_AT = func.coalesce(
    Transaction.paid_at,
    Transaction.paid_after_issue_at,
    Transaction.fulfilled_at,
    Transaction.created_at,
)
RECEIVED_PAYMENT = and_(
    Transaction.status == TransactionStatus.COMPLETED,
    or_(Transaction.issued_by.is_(None), Transaction.paid_after_issue_at.is_not(None)),
)


PAID_PURCHASE = and_(
    RECEIVED_PAYMENT,
    Transaction.is_test.is_(False),
    Transaction.pricing["final_amount"].as_string().cast(Numeric) > 0,
)


def paid_subscription_query(
    user_id: int | SQLColumnExpression[int],
    subscription_id: int | SQLColumnExpression[int],
    plan_id: int | SQLColumnExpression[int],
    subscription_created_at: datetime | SQLColumnExpression[datetime],
) -> Select[tuple[bool]]:
    # Transactions record the purchased plan, but have no foreign key to the subscription.
    completed_at = func.coalesce(Transaction.fulfilled_at, Transaction.created_at)
    amount = Transaction.pricing["final_amount"].as_string().cast(Numeric)
    latest = (
        select(
            completed_at.label("completed_at"),
            Transaction.fulfilled_at,
            and_(RECEIVED_PAYMENT, amount > 0).label("paid"),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.is_test.is_(False),
            Transaction.plan_snapshot["id"].as_integer() == plan_id,
            Transaction.plan_snapshot["panel_key"]
            .as_string()
            .is_not_distinct_from(Subscription.plan_snapshot["panel_key"].as_string()),
            Transaction.status.in_((TransactionStatus.COMPLETED, TransactionStatus.REFUNDED)),
        )
        .order_by(completed_at.desc(), Transaction.id.desc())
        .limit(1)
        .correlate(Subscription)
        .subquery()
    )
    free_replacement = (
        select(PromocodeActivation.id)
        .where(
            PromocodeActivation.user_id == user_id,
            PromocodeActivation.status == PromocodeActivationStatus.APPLIED,
            PromocodeActivation.reward_type_snapshot == PromocodeRewardType.SUBSCRIPTION,
            or_(
                PromocodeActivation.target_subscription_id == subscription_id,
                PromocodeActivation.target_subscription_id.is_(None),
            ),
            PromocodeActivation.activated_at >= latest.c.completed_at,
        )
        .correlate(Subscription, latest)
        .exists()
    )
    return (
        select(latest.c.paid)
        .correlate(Subscription)
        .where(
            or_(latest.c.fulfilled_at.is_(None), latest.c.fulfilled_at >= subscription_created_at),
            ~free_replacement,
        )
    )


class TransactionDaoImpl(TransactionDao):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
        redis: Redis,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort
        self.redis = redis

        self._convert_to_dto = self.conversion_retort.get_converter(Transaction, TransactionDto)
        self._convert_to_dto_list = self.conversion_retort.get_converter(
            list[Transaction],
            list[TransactionDto],
        )

    async def check_additional_capacity(self, user_id: int, limit: int) -> bool:
        # Keep the user lock until the order is persisted. Two checkouts cannot reserve one slot.
        current_id = await self.session.scalar(
            select(User.current_subscription_id)
            .where(User.id == user_id)
            .with_for_update(key_share=True)
        )
        if not current_id or limit <= 1:
            return False
        active = await self.session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.user_id == user_id,
                Subscription.status != SubscriptionStatus.DELETED,
                Subscription.plan_snapshot["additional"].as_boolean().is_(True),
            )
        )
        pending = await self.session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.user_id == user_id,
                or_(
                    Transaction.status == TransactionStatus.PENDING,
                    and_(
                        Transaction.status == TransactionStatus.COMPLETED,
                        ~select(Subscription.id)
                        .where(
                            Subscription.user_id == user_id,
                            Subscription.plan_snapshot["panel_key"].as_string()
                            == Transaction.plan_snapshot["panel_key"].as_string(),
                        )
                        .correlate(Transaction)
                        .exists(),
                    ),
                ),
                Transaction.purchase_type == PurchaseType.NEW,
                Transaction.plan_snapshot["additional"].as_boolean().is_(True),
            )
        )
        return 1 + (active or 0) + (pending or 0) < limit

    async def create(self, transaction: TransactionDto) -> TransactionDto:
        transaction_data = self.retort.dump(transaction)
        transaction_data.pop("id", None)
        # A local PostgreSQL session can reinterpret timezone('UTC', now()) as local time.
        # The sale window and the payment timeout must use the actual instant of reservation.
        transaction_data["created_at"] = transaction.created_at or datetime_now()
        db_transaction = Transaction(**transaction_data)

        self.session.add(db_transaction)
        await self.session.flush()

        logger.debug(f"Created new transaction '{transaction.payment_id}'")
        return self._convert_to_dto(db_transaction)

    async def update(self, transaction: TransactionDto) -> Optional[TransactionDto]:
        if not transaction.changed_data:
            logger.warning("No changes detected in transaction, skipping update")
            return None

        stmt = (
            update(Transaction)
            .where(Transaction.payment_id == transaction.payment_id)
            .values(**transaction.changed_data)
            .returning(Transaction)
        )
        db_transaction = await self.session.scalar(stmt)

        if db_transaction:
            logger.debug(
                f"Transaction '{transaction.payment_id}' updated with '{transaction.changed_data}'"
            )
            return self._convert_to_dto(db_transaction)

        logger.warning(f"Failed to update transaction '{transaction.payment_id}': not found")
        return None

    async def get_by_payment_id(self, payment_id: UUID) -> Optional[TransactionDto]:
        stmt = select(Transaction).where(Transaction.payment_id == payment_id)
        db_transaction = await self.session.scalar(stmt)

        if db_transaction:
            logger.debug(f"Transaction '{payment_id}' found")
            return self._convert_to_dto(db_transaction)

        logger.debug(f"Transaction '{payment_id}' not found")
        return None

    async def get_by_user(self, user_id: int) -> list[TransactionDto]:
        stmt = (
            select(Transaction)
            .where(Transaction.user_id == user_id)
            .order_by(Transaction.created_at.desc())
        )
        result = await self.session.scalars(stmt)
        db_transactions = cast(list, result.all())

        logger.debug(f"Retrieved '{len(db_transactions)}' transactions for user_id '{user_id}'")
        return self._convert_to_dto_list(db_transactions)

    async def has_paid_subscription(
        self, user_id: int, subscription_id: int, plan_id: int, subscription_created_at: datetime
    ) -> bool:
        paid = paid_subscription_query(user_id, subscription_id, plan_id, subscription_created_at)
        stmt = (
            select(paid.scalar_subquery())
            .select_from(Subscription)
            .where(Subscription.id == subscription_id, Subscription.user_id == user_id)
        )
        return bool(await self.session.scalar(stmt))

    async def get_all(self, limit: int = 100, offset: int = 0) -> list[TransactionDto]:
        stmt = (
            select(Transaction)
            .order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.scalars(stmt)
        db_transactions = cast(list, result.all())

        logger.debug(
            f"Retrieved '{len(db_transactions)}' transactions "
            f"with limit '{limit}' and offset '{offset}'"
        )
        return self._convert_to_dto_list(db_transactions)

    async def list_valutix_order_refs(
        self,
        created_from: datetime,
        created_until: datetime,
        after_id: int,
        limit: int,
    ) -> list[tuple[int, UUID, datetime]]:
        stmt = (
            select(Transaction.id, Transaction.payment_id, Transaction.updated_at)
            .where(
                Transaction.gateway_type == PaymentGatewayType.VALUTIX,
                Transaction.created_at >= created_from,
                Transaction.created_at < created_until,
                Transaction.id > after_id,
                # Free checkouts only have a local payment ID.
                Transaction.pricing["final_amount"].as_string().cast(Numeric) > 0,
            )
            .order_by(Transaction.id)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.tuples().all())

    async def get_by_status(self, status: TransactionStatus) -> list[TransactionDto]:
        stmt = select(Transaction).where(Transaction.status == status)
        result = await self.session.scalars(stmt)
        db_transactions = cast(list, result.all())

        logger.debug(f"Found '{len(db_transactions)}' transactions with status '{status}'")
        return self._convert_to_dto_list(db_transactions)

    async def update_status(
        self,
        payment_id: UUID,
        status: TransactionStatus,
    ) -> Optional[TransactionDto]:
        stmt = (
            update(Transaction)
            .where(Transaction.payment_id == payment_id)
            .values(status=status)
            .returning(Transaction)
        )
        db_transaction = await self.session.scalar(stmt)

        if db_transaction:
            logger.debug(f"Transaction '{payment_id}' status updated to '{status}'")
            return self._convert_to_dto(db_transaction)

        logger.warning(f"Failed to update transaction '{payment_id}': not found")
        return None

    async def transition_status(
        self,
        payment_id: UUID,
        new_status: TransactionStatus,
        allowed_current: Iterable[TransactionStatus],
    ) -> Optional[TransactionDto]:
        stmt = (
            update(Transaction)
            .where(
                Transaction.payment_id == payment_id,
                Transaction.status.in_(tuple(allowed_current)),
            )
            .values(status=new_status)
            .returning(Transaction)
        )
        db_transaction = await self.session.scalar(stmt)
        if db_transaction:
            logger.debug(f"Transaction '{payment_id}' transitioned to '{new_status}'")
            return self._convert_to_dto(db_transaction)
        logger.info(f"Transaction '{payment_id}' transition to '{new_status}' did not match")
        return None

    async def exists(self, payment_id: UUID) -> bool:
        stmt = select(select(Transaction).where(Transaction.payment_id == payment_id).exists())
        is_exists = await self.session.scalar(stmt) or False

        logger.debug(f"Transaction '{payment_id}' existence status is '{is_exists}'")
        return is_exists

    async def record_payment_after_issue(
        self, payment_id: UUID, provider_payment_id: str | None
    ) -> None:
        await self.session.execute(
            update(Transaction)
            .where(
                Transaction.payment_id == payment_id,
                Transaction.status == TransactionStatus.COMPLETED,
                Transaction.issued_by.is_not(None),
                Transaction.paid_after_issue_at.is_(None),
            )
            .values(
                paid_after_issue_at=func.now(),
                paid_at=func.coalesce(Transaction.paid_at, func.now()),
                provider_payment_id=func.coalesce(
                    Transaction.provider_payment_id, provider_payment_id
                ),
            )
        )

    async def list_expired_pending(
        self,
        gateway_type: PaymentGatewayType | Iterable[PaymentGatewayType],
        minutes: int = DEFAULT_PAYMENT_TIMEOUT_MINUTES,
    ) -> list[TransactionDto]:
        gateway_types = (
            (gateway_type,) if isinstance(gateway_type, PaymentGatewayType) else tuple(gateway_type)
        )
        stmt = (
            select(Transaction)
            .where(
                Transaction.gateway_type.in_(gateway_types),
                Transaction.status == TransactionStatus.PENDING,
                Transaction.created_at < datetime_now() - timedelta(minutes=minutes),
            )
            .order_by(Transaction.created_at, Transaction.id)
        )
        result = await self.session.scalars(stmt)
        return self._convert_to_dto_list(list(result.all()))

    async def cancel_old(
        self,
        minutes: int = DEFAULT_PAYMENT_TIMEOUT_MINUTES,
        *,
        gateway_timeouts: Optional[Mapping[PaymentGatewayType, int]] = None,
        excluded_gateway: PaymentGatewayType | None = None,
        excluded_gateways: Iterable[PaymentGatewayType] = (),
    ) -> int:
        now = datetime_now()
        overrides = gateway_timeouts or {}
        expired = Transaction.created_at < now - timedelta(minutes=minutes)
        conditions = [
            and_(
                Transaction.gateway_type == gateway_type,
                Transaction.created_at < now - timedelta(minutes=timeout),
            )
            for gateway_type, timeout in overrides.items()
        ]
        if overrides:
            conditions.append(and_(Transaction.gateway_type.not_in(tuple(overrides)), expired))
        else:
            conditions.append(expired)

        stmt = (
            update(Transaction)
            .where(Transaction.status == TransactionStatus.PENDING)
            .where(or_(*conditions))
            .values(status=TransactionStatus.CANCELED)
        )
        if excluded_gateway is not None:
            stmt = stmt.where(Transaction.gateway_type != excluded_gateway)
        stmt = stmt.where(Transaction.gateway_type.not_in(tuple(excluded_gateways)))
        result = await self.session.execute(stmt)
        count = result.rowcount  # type: ignore[attr-defined]

        logger.debug(
            f"Cancelled '{count}' pending transactions; "
            f"default timeout: {minutes} minutes, gateway overrides: {dict(overrides)}"
        )

        return cast(int, count)

    async def count(self) -> int:
        stmt = select(func.count()).select_from(Transaction)
        total = await self.session.scalar(stmt) or 0

        logger.debug(f"Total transactions count is '{total}'")
        return total

    async def count_paying_users(self) -> int:
        stmt = select(func.count(func.distinct(Transaction.user_id))).where(RECEIVED_PAYMENT)

        return await self.session.scalar(stmt) or 0

    async def count_total(self) -> int:
        stmt = select(func.count()).select_from(Transaction)
        return await self.session.scalar(stmt) or 0

    async def count_completed(self) -> int:
        stmt = (
            select(func.count())
            .select_from(Transaction)
            .where(Transaction.status == TransactionStatus.COMPLETED)
        )
        return await self.session.scalar(stmt) or 0

    async def count_free(self) -> int:
        stmt = (
            select(func.count())
            .select_from(Transaction)
            .where(Transaction.pricing["final_amount"].as_float() == 0)
        )
        return await self.session.scalar(stmt) or 0

    async def get_gateway_stats(self) -> list[GatewayStatsDto]:
        now = datetime_now().astimezone(await get_shop_zone(self.session))
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_ago = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        month_ago = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last_month_end = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last_month_start = (last_month_end - timedelta(days=1)).replace(day=1)

        final_amount = Transaction.pricing["final_amount"].as_float()
        original_amount = Transaction.pricing["original_amount"].as_float()
        plan_amount = func.coalesce(Transaction.pricing["plan_amount"].as_float(), final_amount)
        is_free = final_amount == 0
        is_completed = Transaction.status == TransactionStatus.COMPLETED
        received = and_(RECEIVED_PAYMENT, Transaction.is_test.is_(False))

        stmt = select(
            Transaction.gateway_type,
            func.count().label("total_transactions"),
            func.sum(case((is_completed, 1), else_=0)).label("completed_transactions"),
            func.sum(case((is_free, 1), else_=0)).label("free_transactions"),
            func.sum(case((received, final_amount), else_=0.0)).label("total_income"),
            func.sum(
                case(
                    (
                        and_(received, RECEIVED_AT >= today_start),
                        final_amount,
                    ),
                    else_=0.0,
                )
            ).label("daily_income"),
            func.sum(
                case(
                    (
                        and_(received, RECEIVED_AT >= week_ago),
                        final_amount,
                    ),
                    else_=0.0,
                )
            ).label("weekly_income"),
            func.sum(
                case(
                    (
                        and_(received, RECEIVED_AT >= month_ago),
                        final_amount,
                    ),
                    else_=0.0,
                )
            ).label("monthly_income"),
            func.sum(
                case(
                    (
                        and_(
                            received,
                            RECEIVED_AT >= last_month_start,
                            RECEIVED_AT < last_month_end,
                        ),
                        final_amount,
                    ),
                    else_=0.0,
                )
            ).label("last_month_income"),
            func.sum(case((and_(received, ~is_free), 1), else_=0)).label("paid_count"),
            func.sum(case((received, original_amount - plan_amount), else_=0.0)).label(
                "total_discounts"
            ),
        ).group_by(Transaction.gateway_type)

        result = await self.session.execute(stmt)
        rows = result.mappings().all()

        logger.debug(f"Gateway stats fetched for {len(rows)} gateways")
        return [
            GatewayStatsDto(
                gateway_type=row["gateway_type"],
                total_income=Decimal(row["total_income"] or 0),
                daily_income=Decimal(row["daily_income"] or 0),
                weekly_income=Decimal(row["weekly_income"] or 0),
                monthly_income=Decimal(row["monthly_income"] or 0),
                last_month_income=Decimal(row["last_month_income"] or 0),
                paid_count=int(row["paid_count"] or 0),
                total_discounts=Decimal(row["total_discounts"] or 0),
                total_transactions=int(row["total_transactions"] or 0),
                completed_transactions=int(row["completed_transactions"] or 0),
                free_transactions=int(row["free_transactions"] or 0),
            )
            for row in rows
        ]

    async def get_plan_income(self) -> list[PlanIncomeDto]:
        plan_id_expr = Transaction.plan_snapshot["id"].as_integer()
        final_amount_expr = Transaction.pricing["final_amount"].as_float()

        stmt = (
            select(
                plan_id_expr.label("plan_id"),
                Transaction.currency.label("currency"),
                func.sum(final_amount_expr).label("total_income"),
            )
            .where(
                RECEIVED_PAYMENT,
                plan_id_expr.isnot(None),
            )
            .group_by(plan_id_expr, Transaction.currency)
        )

        result = await self.session.execute(stmt)
        logger.debug("Plan income stats fetched")
        return [
            PlanIncomeDto(
                plan_id=row["plan_id"],
                currency=row["currency"].symbol,
                total_income=float(row["total_income"] or 0),
            )
            for row in result.mappings()
        ]

    async def get_recent_pending(
        self,
        user_id: int,
        plan_id: int,
        duration_days: int,
        gateway_type: PaymentGatewayType,
    ) -> Optional[TransactionDto]:
        threshold = datetime_now() - timedelta(minutes=15)
        stmt = (
            select(Transaction)
            .where(
                Transaction.user_id == user_id,
                Transaction.gateway_type == gateway_type,
                Transaction.status == TransactionStatus.PENDING,
                Transaction.plan_snapshot["id"].as_integer() == plan_id,
                Transaction.plan_snapshot["duration"].as_integer() == duration_days,
                Transaction.created_at >= threshold,
            )
            .order_by(Transaction.created_at.desc())
            .limit(1)
        )
        db_transaction = await self.session.scalar(stmt)

        if db_transaction:
            logger.debug(
                f"Found recent pending transaction for user_id '{user_id}', "
                f"plan_id '{plan_id}', duration '{duration_days}'"
            )
            return self._convert_to_dto(db_transaction)

        logger.debug(
            f"No recent pending transaction for user_id '{user_id}', "
            f"plan_id '{plan_id}', duration '{duration_days}'"
        )
        return None

    async def get_user_payment_stats(
        self,
        user_id: int,
    ) -> tuple[Optional[datetime], list[UserPaymentStatsDto]]:
        last_payment_stmt = (
            select(Transaction.created_at)
            .where(
                Transaction.user_id == user_id,
                RECEIVED_PAYMENT,
            )
            .order_by(Transaction.created_at.desc())
            .limit(1)
        )

        amounts_stmt = (
            select(
                Transaction.currency.label("currency"),
                func.sum(Transaction.pricing["final_amount"].as_float()).label("total_amount"),
            )
            .where(
                Transaction.user_id == user_id,
                RECEIVED_PAYMENT,
                Transaction.pricing["final_amount"].as_float() > 0,
            )
            .group_by(Transaction.currency)
        )

        last_payment_at = await self.session.scalar(last_payment_stmt)
        amounts_rows = (await self.session.execute(amounts_stmt)).mappings().all()

        return last_payment_at, [
            UserPaymentStatsDto(
                currency=row["currency"].symbol,
                total_amount=float(row["total_amount"] or 0),
            )
            for row in amounts_rows
        ]

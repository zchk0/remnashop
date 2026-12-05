from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID, uuid4

from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Cryptographer
from src.application.common.dao import SubscriptionDao, TransactionDao
from src.application.dto import PaymentResultDto, SubscriptionDto, TransactionDto
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.enums import PaymentGatewayType, PurchaseType, TransactionStatus
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import RecurringPayment, YooKassaMandate
from src.infrastructure.payment_gateways.yookassa import YookassaGateway

CONSENT_VERSION = 1
# YooKassa keeps an idempotency key for 24 hours. An ambiguous attempt beyond
# that window must be reconciled by an operator before another charge is made.
RETRY_WINDOW = timedelta(hours=23)


class YooKassaAutopayService:
    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        cryptographer: Cryptographer,
        transaction_dao: TransactionDao,
        subscription_dao: SubscriptionDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
    ) -> None:
        self.session = session
        self.redis = redis
        self.cryptographer = cryptographer
        self.transaction_dao = transaction_dao
        self.subscription_dao = subscription_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance

    async def current(self, user_id: int) -> YooKassaMandate | None:
        result = await self.session.scalars(
            select(YooKassaMandate).where(
                YooKassaMandate.user_id == user_id, YooKassaMandate.cancelled_at.is_(None)
            )
        )
        return result.one_or_none()

    async def enroll(
        self, user_id: int, create_payment: Callable[[], Awaitable[PaymentResultDto]]
    ) -> PaymentResultDto:
        async with self.redis.lock(f"platega-autopay:{user_id}", timeout=300, blocking_timeout=5):
            if await self.current(user_id) is not None or await self._has_platega_autopay(user_id):
                raise ValueError("Cancel the existing automatic renewal before starting another")
            payment = await create_payment()
            if not payment.url:
                raise ValueError("YooKassa returned no checkout URL")
            self.session.add(
                YooKassaMandate(
                    seed_payment_id=payment.id,
                    user_id=user_id,
                    payment_url=payment.url,
                    consent_version=CONSENT_VERSION,
                    consented_at=datetime_now(),
                )
            )
            await self.session.commit()
            return payment

    async def cancel(self, user_id: int, seed_payment_id: UUID) -> None:
        async with self.redis.lock(f"platega-autopay:{user_id}", timeout=300, blocking_timeout=5):
            mandate = await self.current(user_id)
            if mandate and mandate.seed_payment_id == seed_payment_id:
                self._cancel(mandate)
            await self.session.commit()

    async def due(self) -> list[tuple[int, UUID]]:
        rows = await self.session.execute(
            select(YooKassaMandate.user_id, YooKassaMandate.seed_payment_id)
            .where(
                YooKassaMandate.cancelled_at.is_(None),
                or_(
                    YooKassaMandate.next_charge_at.is_(None),
                    YooKassaMandate.next_charge_at <= datetime_now(),
                ),
            )
            .order_by(YooKassaMandate.next_charge_at, YooKassaMandate.consented_at)
            .limit(250)
        )
        return [(user_id, payment_id) for user_id, payment_id in rows]

    async def prepare_charge(self, user_id: int, seed_payment_id: UUID) -> UUID | None:
        async with self.redis.lock(f"platega-autopay:{user_id}", timeout=300, blocking_timeout=5):
            try:
                mandate = await self.current(user_id)
                if mandate is None or mandate.seed_payment_id != seed_payment_id:
                    return None
                seed = await self.transaction_dao.get_by_payment_id(seed_payment_id)
                subscription = await self.subscription_dao.get_current(user_id)
                if seed is None or seed.status in {
                    TransactionStatus.CANCELED,
                    TransactionStatus.REFUNDED,
                }:
                    self._cancel(mandate)
                    return None
                if seed.status != TransactionStatus.COMPLETED or not seed.fulfilled_at:
                    mandate.next_charge_at = datetime_now() + timedelta(minutes=5)
                    return None
                if seed.issued_by is not None or await self._has_platega_autopay(user_id):
                    self._cancel(mandate)
                    return None
                if not mandate.encrypted_method:
                    await self._activate(mandate, seed, subscription)
                    return None
                return await self._renew(mandate, seed, subscription)
            except Exception:
                await self.session.rollback()
                raise
            finally:
                await self.session.commit()

    async def _activate(
        self, mandate: YooKassaMandate, seed: TransactionDto, subscription: SubscriptionDto | None
    ) -> None:
        if not subscription or subscription.plan_snapshot.id != seed.plan_snapshot.id:
            # The transaction status can be saved just before the subscription is provisioned.
            mandate.next_charge_at = datetime_now() + timedelta(minutes=5)
            return
        gateway = await self._gateway()
        method = await gateway.get_saved_method(seed)
        if method is None:
            self._cancel(mandate)
            return
        mandate.encrypted_method = self.cryptographer.encrypt(method)
        mandate.subscription_id = subscription.id
        mandate.next_charge_at = subscription.expire_at

    async def _renew(
        self, mandate: YooKassaMandate, seed: TransactionDto, subscription: SubscriptionDto | None
    ) -> UUID | None:
        if mandate.attempt_payment_id:
            return await self._reconcile_attempt(mandate, subscription)
        if (
            not subscription
            or subscription.id != mandate.subscription_id
            or (subscription.plan_snapshot.id != seed.plan_snapshot.id)
        ):
            self._cancel(mandate)
            return None
        now = datetime_now()
        if not mandate.attempt_id and subscription.expire_at > now:
            mandate.next_charge_at = subscription.expire_at
            return None
        gateway = await self._gateway()
        if not gateway.data.is_active or not gateway.settings.autopay_enabled:
            mandate.next_charge_at = now + timedelta(hours=1)
            return None
        attempt_id = mandate.attempt_id or uuid4()
        started = mandate.attempt_started_at or now
        if now - started >= RETRY_WINDOW:
            logger.error(f"YooKassa charge '{attempt_id}' needs manual reconciliation")
            self._cancel(mandate)
            return None
        mandate.attempt_id = attempt_id
        mandate.attempt_started_at = started
        await self.session.commit()
        method = self.cryptographer.decrypt(mandate.encrypted_method or "")
        payment_id = await gateway.charge_saved_method(seed, attempt_id, method)
        if await self.transaction_dao.get_by_payment_id(payment_id) is None:
            await self.transaction_dao.create(
                TransactionDto(
                    user_id=seed.user_id,
                    payment_id=payment_id,
                    status=TransactionStatus.PENDING,
                    purchase_type=PurchaseType.RENEW,
                    gateway_type=PaymentGatewayType.YOOKASSA,
                    gateway_account=seed.gateway_account,
                    payment_method="bank_card",
                    pricing=seed.pricing,
                    currency=seed.currency,
                    plan_snapshot=seed.plan_snapshot,
                )
            )
        mandate.attempt_payment_id = payment_id
        return payment_id

    async def _reconcile_attempt(
        self, mandate: YooKassaMandate, subscription: SubscriptionDto | None
    ) -> UUID | None:
        payment_id = mandate.attempt_payment_id
        if payment_id is None:
            return None
        order = await self.transaction_dao.get_by_payment_id(payment_id)
        if order is None or order.status in {
            TransactionStatus.CANCELED,
            TransactionStatus.REFUNDED,
        }:
            self._cancel(mandate)
            return None
        if order.status != TransactionStatus.COMPLETED:
            return payment_id
        if not order.fulfilled_at:
            return None
        if not subscription or subscription.expire_at <= datetime_now():
            return None
        mandate.next_charge_at = subscription.expire_at
        mandate.attempt_id = None
        mandate.attempt_started_at = None
        mandate.attempt_payment_id = None
        return None

    async def _has_platega_autopay(self, user_id: int) -> bool:
        return bool(
            await self.session.scalar(
                select(
                    exists().where(
                        RecurringPayment.user_id == user_id,
                        RecurringPayment.status.in_(("Pending", "Active", "PastDue")),
                    )
                )
            )
        )

    async def _gateway(self) -> YookassaGateway:
        gateway = await self.get_payment_gateway_instance.for_webhook(PaymentGatewayType.YOOKASSA)
        if not isinstance(gateway, YookassaGateway):
            raise ValueError("YooKassa is not configured")
        return gateway

    @staticmethod
    def _cancel(mandate: YooKassaMandate) -> None:
        mandate.cancelled_at = datetime_now()
        mandate.encrypted_method = None

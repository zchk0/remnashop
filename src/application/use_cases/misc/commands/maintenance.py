from httpx import HTTPError
from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import BroadcastDao, PaymentGatewayDao, TransactionDao
from src.application.common.uow import UnitOfWork
from src.application.dto import TransactionDto, UserDto
from src.application.dto.payment_gateway import FlippayGatewaySettingsDto
from src.application.use_cases.gateways.commands.payment import ProcessPayment, ProcessPaymentDto
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.enums import PaymentGatewayType, TransactionStatus
from src.core.exceptions import GatewayNotConfiguredError
from src.infrastructure.payment_gateways import PlategaGateway
from src.infrastructure.payment_gateways.base import (
    STATUS_CHECK_GATEWAYS,
    has_payment_status_lookup,
)


class CancelOldTransactions(Interactor[None, None]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        transaction_dao: TransactionDao,
        gateway_dao: PaymentGatewayDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
        process_payment: ProcessPayment,
    ) -> None:
        self.uow = uow
        self.transaction_dao = transaction_dao
        self.gateway_dao = gateway_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance
        self.process_payment = process_payment

    async def _execute(self, actor: UserDto, data: None) -> None:
        async with self.uow:
            gateway_timeouts = {}
            gateway = await self.gateway_dao.get_by_type(PaymentGatewayType.FLIPPAY)
            if gateway and isinstance(gateway.settings, FlippayGatewaySettingsDto):
                gateway_timeouts[gateway.type] = gateway.settings.payment_timeout_minutes
            await self.transaction_dao.cancel_old(
                gateway_timeouts=gateway_timeouts,
                excluded_gateway=PaymentGatewayType.PLATEGA,
                excluded_gateways=STATUS_CHECK_GATEWAYS,
            )
            expired_platega = await self.transaction_dao.list_expired_pending(
                PaymentGatewayType.PLATEGA
            )
            expired_provider_orders = await self.transaction_dao.list_expired_pending(
                STATUS_CHECK_GATEWAYS
            )
            platega = None
            if any(transaction.is_platega_one_time_payment for transaction in expired_platega):
                try:
                    instance = await self.get_payment_gateway_instance.for_webhook(
                        PaymentGatewayType.PLATEGA
                    )
                    if not isinstance(instance, PlategaGateway):
                        raise GatewayNotConfiguredError("Platega is not configured")
                    platega = instance
                except (ValueError, GatewayNotConfiguredError) as error:
                    logger.warning(f"Keeping expired Platega payments pending: {error}")
            await self.uow.commit()

        for transaction in expired_platega:
            try:
                await self._reconcile_platega(transaction, platega)
            except Exception:
                logger.exception(
                    f"Could not reconcile expired Platega order '{transaction.payment_id}'"
                )

        for transaction in expired_provider_orders:
            try:
                await self._reconcile_provider_order(transaction)
            except Exception:
                logger.exception(f"Could not reconcile expired order '{transaction.payment_id}'")

        logger.info("Processed expired payment transactions")

    async def _reconcile_provider_order(self, transaction: TransactionDto) -> None:
        status = TransactionStatus.CANCELED
        method = None
        if not transaction.pricing.is_free:
            if not has_payment_status_lookup(transaction):
                return
            async with self.uow:
                gateway = await self.get_payment_gateway_instance.for_webhook(
                    transaction.gateway_type
                )
                await self.uow.commit()
            check = await gateway.check_payment(transaction)
            if check.status == TransactionStatus.COMPLETED:
                status = TransactionStatus.COMPLETED
                method = check.method
            elif check.status not in {TransactionStatus.PENDING, TransactionStatus.CANCELED}:
                return
        await self.process_payment.system(
            ProcessPaymentDto(
                payment_id=transaction.payment_id,
                new_transaction_status=status,
                gateway_type=transaction.gateway_type,
                recover_canceled=status == TransactionStatus.COMPLETED,
                confirmed_method=method,
                status_checked=True,
            )
        )

    async def _reconcile_platega(
        self, transaction: TransactionDto, gateway: PlategaGateway | None
    ) -> None:
        status = TransactionStatus.CANCELED
        if transaction.is_platega_one_time_payment:
            if gateway is None:
                return
            try:
                provider_status = await gateway.get_payment_status(transaction)
            except (HTTPError, ValueError) as error:
                logger.warning(f"Keeping Platega order '{transaction.payment_id}' pending: {error}")
                return
            if provider_status == "CONFIRMED":
                status = TransactionStatus.COMPLETED
            elif provider_status not in {"PENDING", "CANCELED"}:
                return
        await self.process_payment.system(
            ProcessPaymentDto(
                payment_id=transaction.payment_id,
                new_transaction_status=status,
                gateway_type=PaymentGatewayType.PLATEGA,
                recover_canceled=status == TransactionStatus.COMPLETED,
            )
        )


class ClearOldBroadcasts(Interactor[None, None]):
    required_permission = None

    def __init__(self, uow: UnitOfWork, broadcast_dao: BroadcastDao) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao

    async def _execute(self, actor: UserDto, data: None) -> None:
        async with self.uow:
            await self.broadcast_dao.delete_old()
            await self.uow.commit()

        logger.info("Cleaned up old broadcasts from database")

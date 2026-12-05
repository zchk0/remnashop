from dataclasses import dataclass
from uuid import UUID

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import TransactionDao
from src.application.common.policy import Permission
from src.application.dto import TransactionDto, UserDto
from src.application.use_cases.gateways.commands.payment import ProcessPayment, ProcessPaymentDto
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.enums import PaymentGatewayType, TransactionStatus
from src.core.exceptions import PurchaseError
from src.infrastructure.payment_gateways import FlippayGateway, PlategaGateway, RivaraGateway
from src.infrastructure.payment_gateways.base import (
    BasePaymentGateway,
    PaymentStatus,
    has_payment_status_lookup,
)


def can_recheck_payment(transaction: TransactionDto) -> bool:
    return (
        not transaction.is_test
        and not transaction.pricing.is_free
        and (
            transaction.is_platega_one_time_payment
            or has_payment_status_lookup(transaction)
            or transaction.gateway_type
            in {PaymentGatewayType.FLIPPAY, PaymentGatewayType.RIVARAPAY}
        )
    )


@dataclass(frozen=True)
class RecheckPaymentResultDto:
    provider_status: str
    processed: bool = False
    is_paid: bool = False


async def _get_payment_status(
    gateway: BasePaymentGateway, transaction: TransactionDto
) -> PaymentStatus:
    if isinstance(gateway, PlategaGateway):
        status = await gateway.get_payment_status(transaction)
        return PaymentStatus(status, TransactionStatus.COMPLETED if status == "CONFIRMED" else None)
    if isinstance(gateway, RivaraGateway):
        if transaction.provider_payment_id is None:
            raise ValueError("Rivara Pay provider payment ID is missing")
        payment = await gateway.get_payment(transaction.provider_payment_id)
        gateway.validate_payment_data(payment, transaction)
        status = payment.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Rivara Pay payment status is missing")
        return PaymentStatus(status, TransactionStatus.COMPLETED if status == "SUCCEEDED" else None)
    if not isinstance(gateway, FlippayGateway):
        return await gateway.check_payment(transaction)
    payment = await gateway.get_payment(transaction.payment_id)
    if UUID(str(payment.get("order_id"))) != transaction.payment_id:
        raise ValueError("Payment recheck transaction ID mismatch")
    status = payment.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("Payment recheck transaction status is missing")
    status = status.strip().upper()
    is_paid = status == "SUCCESS"
    if is_paid:
        FlippayGateway.validate_payment_data(payment, transaction)
    return PaymentStatus(status, TransactionStatus.COMPLETED if is_paid else None)


class RecheckPayment(Interactor[UUID, RecheckPaymentResultDto]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(
        self,
        transaction_dao: TransactionDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
        process_payment: ProcessPayment,
    ) -> None:
        self.transaction_dao = transaction_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance
        self.process_payment = process_payment

    async def _execute(self, actor: UserDto, payment_id: UUID) -> RecheckPaymentResultDto:
        transaction = await self.transaction_dao.get_by_payment_id(payment_id)
        if transaction is None or not can_recheck_payment(transaction):
            raise ValueError("Transaction is not available for payment recheck")

        # Disabling new payments must not prevent recovery of an existing paid order.
        gateway = await self.get_payment_gateway_instance.for_webhook(transaction.gateway_type)
        check = await _get_payment_status(gateway, transaction)
        logger.info(
            f"Payment recheck '{payment_id}' by {actor.log}: "
            f"{transaction.gateway_type} status '{check.provider_status}'"
        )
        if check.status != TransactionStatus.COMPLETED:
            return RecheckPaymentResultDto(provider_status=check.provider_status)

        try:
            processed = await self.process_payment.system(
                ProcessPaymentDto(
                    payment_id=payment_id,
                    new_transaction_status=TransactionStatus.COMPLETED,
                    gateway_type=transaction.gateway_type,
                    recover_canceled=True,
                    confirmed_method=check.method,
                    status_checked=True,
                )
            )
        except PurchaseError:
            raise
        except Exception as error:
            logger.warning(f"Payment recovery '{payment_id}' failed: {error}")
            raise PurchaseError(error) from error
        return RecheckPaymentResultDto(
            provider_status=check.provider_status, processed=processed, is_paid=True
        )

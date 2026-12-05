from dataclasses import dataclass
from uuid import UUID

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import TransactionDao, UserDao
from src.application.common.policy import Permission
from src.application.dto import TransactionDto, UserDto
from src.application.use_cases.gateways.commands.payment import ProcessPayment, ProcessPaymentDto
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.enums import PaymentGatewayType, TransactionStatus
from src.infrastructure.payment_gateways.telegram_stars import TelegramStarsGateway
from src.infrastructure.payment_gateways.yookassa import YookassaGateway


def can_issue_order(transaction: TransactionDto) -> bool:
    return (
        transaction.status in {TransactionStatus.PENDING, TransactionStatus.CANCELED}
        and not transaction.is_test
        and not transaction.pricing.is_free
        and transaction.issued_by is None
        and not (
            transaction.gateway_type == PaymentGatewayType.PLATEGA
            and transaction.payment_method == "6"
        )
    )


def can_refund_order(transaction: TransactionDto) -> bool:
    return (
        transaction.status == TransactionStatus.COMPLETED
        and not transaction.pricing.is_free
        and (transaction.issued_by is None or transaction.paid_after_issue_at is not None)
        and (
            transaction.gateway_type == PaymentGatewayType.YOOKASSA
            or (
                transaction.gateway_type == PaymentGatewayType.TELEGRAM_STARS
                and bool(transaction.provider_payment_id)
            )
        )
    )


@dataclass(frozen=True)
class IssueOrderDto:
    payment_id: UUID
    reason: str


class IssueOrder(Interactor[IssueOrderDto, bool]):
    required_permission = Permission.USER_SUBSCRIPTION_EDITOR

    def __init__(self, transaction_dao: TransactionDao, process_payment: ProcessPayment) -> None:
        self.transaction_dao = transaction_dao
        self.process_payment = process_payment

    async def _execute(self, actor: UserDto, data: IssueOrderDto) -> bool:
        reason = data.reason.strip()
        if not 1 <= len(reason) <= 500:
            raise ValueError("An issuance reason of 1–500 characters is required")
        transaction = await self.transaction_dao.get_by_payment_id(data.payment_id)
        if transaction is None or not can_issue_order(transaction):
            return False
        return await self.process_payment.system(
            ProcessPaymentDto(
                payment_id=data.payment_id,
                gateway_type=transaction.gateway_type,
                new_transaction_status=TransactionStatus.COMPLETED,
                issued_by=actor.id,
                issue_reason=reason,
            )
        )


class RefundOrder(Interactor[UUID, str]):
    required_permission = Permission.REMNASHOP_GATEWAYS

    def __init__(
        self,
        transaction_dao: TransactionDao,
        user_dao: UserDao,
        get_payment_gateway_instance: GetPaymentGatewayInstance,
        process_payment: ProcessPayment,
    ) -> None:
        self.transaction_dao = transaction_dao
        self.user_dao = user_dao
        self.get_payment_gateway_instance = get_payment_gateway_instance
        self.process_payment = process_payment

    async def _execute(self, actor: UserDto, payment_id: UUID) -> str:
        transaction = await self.transaction_dao.get_by_payment_id(payment_id)
        if transaction is None:
            raise ValueError("Order is unavailable")
        if transaction.status == TransactionStatus.REFUNDED:
            return "succeeded"
        if not can_refund_order(transaction):
            raise ValueError("Order is unavailable for refund")

        gateway = await self.get_payment_gateway_instance.for_webhook(transaction.gateway_type)
        if isinstance(gateway, YookassaGateway):
            status = await gateway.refund_payment(transaction)
        elif isinstance(gateway, TelegramStarsGateway):
            user = await self.user_dao.get_by_id(transaction.user_id)
            if not user or not user.telegram_id or not transaction.provider_payment_id:
                raise ValueError("Telegram Stars payer or charge ID is unavailable")
            await gateway.refund_payment(user.telegram_id, transaction.provider_payment_id)
            status = "succeeded"
        else:
            raise ValueError("The gateway does not support a refund")

        logger.info(f"Refund '{payment_id}' requested by '{actor.id}', status '{status}'")
        if status == "succeeded":
            await self.process_payment.system(
                ProcessPaymentDto(
                    payment_id=payment_id,
                    gateway_type=transaction.gateway_type,
                    new_transaction_status=TransactionStatus.REFUNDED,
                    status_checked=True,
                )
            )
        return status

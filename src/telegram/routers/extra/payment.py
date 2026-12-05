from uuid import UUID

from aiogram import F, Router
from aiogram.types import Message, PreCheckoutQuery
from dishka import FromDishka
from loguru import logger

from src.application.common.dao import TransactionDao
from src.application.dto import TelegramUserDto, TransactionDto
from src.application.use_cases.gateways.commands.operations import RefundOrder
from src.application.use_cases.gateways.commands.payment import ProcessPayment, ProcessPaymentDto
from src.core.enums import PaymentGatewayType, TransactionStatus

router = Router(name=__name__)


async def _get_stars_order(
    payload: str, user: TelegramUserDto, currency: str, amount: int, dao: TransactionDao
) -> TransactionDto | None:
    try:
        payment_id = UUID(payload)
    except ValueError:
        return None
    order = await dao.get_by_payment_id(payment_id)
    if (
        order is None
        or order.user_id != user.id
        or order.gateway_type != PaymentGatewayType.TELEGRAM_STARS
        or currency != "XTR"
        or order.currency.value != currency
        or int(order.pricing.final_amount) != amount
        or amount <= 0
    ):
        return None
    return order


@router.pre_checkout_query()
async def on_pre_checkout(
    pre_checkout_query: PreCheckoutQuery,
    user: TelegramUserDto,
    transaction_dao: FromDishka[TransactionDao],
) -> None:
    order = await _get_stars_order(
        pre_checkout_query.invoice_payload,
        user,
        pre_checkout_query.currency,
        pre_checkout_query.total_amount,
        transaction_dao,
    )
    if order is not None and order.status == TransactionStatus.PENDING:
        await pre_checkout_query.answer(ok=True)
        return
    logger.warning(f"{user.log} Stars pre-checkout did not match a pending order")
    await pre_checkout_query.answer(
        ok=False,
        error_message=(
            "Заказ недоступен. Создайте новый счёт."
            if user.language.value == "ru"
            else "This order is unavailable. Create a new invoice."
        ),
    )


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message,
    user: TelegramUserDto,
    process_payment: FromDishka[ProcessPayment],
    transaction_dao: FromDishka[TransactionDao],
    refund_order: FromDishka[RefundOrder],
) -> None:
    payment = message.successful_payment

    if not payment:
        return

    order = await _get_stars_order(
        payment.invoice_payload, user, payment.currency, payment.total_amount, transaction_dao
    )
    if order is None:
        logger.warning(f"{user.log} Stars receipt does not match an order")
        return
    await process_payment.system(
        ProcessPaymentDto(
            payment_id=order.payment_id,
            new_transaction_status=TransactionStatus.COMPLETED,
            gateway_type=PaymentGatewayType.TELEGRAM_STARS,
            callback_payment_id=payment.telegram_payment_charge_id,
            status_checked=True,
        )
    )
    if order.is_test:
        await refund_order.system(order.payment_id)

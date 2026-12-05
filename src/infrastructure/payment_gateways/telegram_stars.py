import uuid
from decimal import Decimal
from typing import Union
from urllib.parse import urlsplit
from uuid import UUID

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import LabeledPrice
from fastapi import Request
from loguru import logger

from src.application.dto import PaymentResultDto
from src.core.enums import TransactionStatus

from .base import BasePaymentGateway
from .diagnostics import PaymentGatewayTimeout


# https://core.telegram.org/api/stars/
class TelegramStarsGateway(BasePaymentGateway):
    async def refund_payment(self, telegram_id: int, charge_id: str) -> None:
        try:
            await self.bot.refund_star_payment(
                user_id=telegram_id,
                telegram_payment_charge_id=charge_id,
            )
        except TelegramBadRequest as error:
            if "CHARGE_ALREADY_REFUNDED" not in error.message:
                raise

    async def handle_create_payment(self, amount: Decimal, details: str) -> PaymentResultDto:
        prices = [LabeledPrice(label=self.data.currency, amount=int(amount))]
        payment_id = uuid.uuid4()

        try:
            payment_url = await self.bot.create_invoice_link(
                title=details[:32],
                description=details[:255],
                payload=str(payment_id),
                currency=self.data.currency,
                prices=prices,
            )

            return PaymentResultDto(id=payment_id, url=payment_url)

        except Exception as e:
            if isinstance(e, TelegramNetworkError) and isinstance(e.__cause__, TimeoutError):
                PaymentGatewayTimeout(
                    gateway_type=self.data.type,
                    error_type=type(e.__cause__).__name__,
                    phase="request",
                    method="POST",
                    host=urlsplit(self.bot.session.api.base).hostname or "—",
                    timeout_seconds=self.bot.session.timeout,
                ).attach_to(e)
            logger.exception(f"An unexpected error occurred while creating payment: {e}")
            raise

    async def handle_webhook(self, request: Request) -> Union[tuple[UUID, TransactionStatus], None]:
        raise NotImplementedError()

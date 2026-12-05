from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from ipaddress import ip_address, ip_network
from typing import Optional, Protocol
from uuid import UUID

import orjson
from aiogram import Bot
from fastapi import Request, Response
from httpx import AsyncClient, Timeout
from httpx import Request as HttpRequest
from loguru import logger
from starlette.datastructures import Headers

from src.application.dto import PaymentGatewayDto, PaymentResultDto, TransactionDto
from src.core.config import AppConfig
from src.core.constants import T_ME
from src.core.enums import PaymentGatewayType, TransactionStatus

from .diagnostics import PAYMENT_GATEWAY_EXTENSION


class PaymentGatewayFactory(Protocol):
    def __call__(self, gateway: "PaymentGatewayDto") -> "BasePaymentGateway": ...


@dataclass(frozen=True)
class PaymentStatus:
    provider_status: str
    status: TransactionStatus | None
    method: str | None = None


STATUS_CHECK_GATEWAYS = frozenset(
    {
        PaymentGatewayType.VALUTIX,
        PaymentGatewayType.YOOKASSA,
        PaymentGatewayType.CRYPTOMUS,
        PaymentGatewayType.HELEKET,
        PaymentGatewayType.CRYPTOPAY,
        PaymentGatewayType.FREEKASSA,
        PaymentGatewayType.MULENPAY,
        PaymentGatewayType.PAYMASTER,
        PaymentGatewayType.ROBOKASSA,
        PaymentGatewayType.URLPAY,
        PaymentGatewayType.WATA,
    }
)
GATEWAYS_REQUIRING_PROVIDER_ID = frozenset(
    {
        PaymentGatewayType.CRYPTOPAY,
        PaymentGatewayType.MULENPAY,
        PaymentGatewayType.ROBOKASSA,
        PaymentGatewayType.URLPAY,
    }
)


def has_payment_status_lookup(transaction: TransactionDto, callback_id: str | None = None) -> bool:
    return (
        transaction.gateway_type in STATUS_CHECK_GATEWAYS
        and not transaction.pricing.is_free
        and (
            transaction.gateway_type not in GATEWAYS_REQUIRING_PROVIDER_ID
            or bool(transaction.provider_payment_id or callback_id)
        )
    )


def validate_payment_amount(
    transaction: TransactionDto,
    amount: object,
    currency: object,
    *,
    allow_overpayment: bool = False,
) -> None:
    try:
        value = Decimal(str(amount))
    except InvalidOperation as error:
        raise ValueError("Invalid provider payment amount") from error
    expected = transaction.pricing.final_amount
    if not value.is_finite() or value < expected or (value > expected and not allow_overpayment):
        raise ValueError("Provider payment amount does not match the order")
    if str(currency).upper() != transaction.currency.value:
        raise ValueError("Provider payment currency does not match the order")


class BasePaymentGateway(ABC):
    data: PaymentGatewayDto
    bot: Bot

    _bot_username: Optional[str]

    NETWORKS: list[str] = []

    def __init__(self, gateway: PaymentGatewayDto, bot: Bot, config: AppConfig) -> None:
        self.data = gateway
        self.bot = bot
        self.config = config
        self._bot_username: Optional[str] = None

        logger.debug(f"{self.__class__.__name__} Initialized")

    @abstractmethod
    async def handle_create_payment(self, amount: Decimal, details: str) -> PaymentResultDto: ...

    @abstractmethod
    async def handle_webhook(self, request: Request) -> tuple[UUID, TransactionStatus] | None: ...

    async def build_webhook_response(self, request: Request) -> Response:
        return Response(status_code=200)

    async def check_payment(
        self, transaction: TransactionDto, callback_id: str | None = None
    ) -> PaymentStatus:
        raise ValueError(f"{self.data.type} does not support a payment status lookup")

    async def _get_bot_redirect_url(self) -> str:
        if self._bot_username is None:
            self._bot_username = (await self.bot.get_me()).username
        return f"{T_ME}{self._bot_username}"

    async def _get_webhook_data(self, request: Request) -> dict:
        try:
            data = orjson.loads(await request.body())
            logger.debug(f"Webhook data: {data}")

            if not isinstance(data, dict):
                raise ValueError("Payload is not a dictionary")

            return data
        except (orjson.JSONDecodeError, ValueError) as e:
            logger.error(f"Failed to parse webhook payload: {e}")
            raise ValueError("Invalid webhook payload") from e

    def _make_client(
        self,
        base_url: str,
        auth: Optional[tuple[str, str]] = None,
        headers: Optional[dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> AsyncClient:
        return AsyncClient(
            base_url=base_url,
            auth=auth,
            headers=headers,
            timeout=Timeout(timeout),
            event_hooks={"request": [self._set_request_context]},
        )

    async def _set_request_context(self, request: HttpRequest) -> None:
        # Keep HTTPX's original exception types so gateway retry policies still work.
        request.extensions[PAYMENT_GATEWAY_EXTENSION] = self.data.type.value

    def _is_test_payment(self, payment_id: str) -> bool:
        return payment_id.startswith("test:")

    def _is_ip_in_network(self, ip: str, network: str) -> bool:
        try:
            return ip_address(ip) in ip_network(network, strict=False)
        except Exception as e:
            logger.error(f"Failed to check IP '{ip}' in network '{network}': {e}")
            return False

    def _is_ip_trusted(self, ip: str) -> bool:
        return any(self._is_ip_in_network(ip, net) for net in self.NETWORKS)

    def _get_ip(self, headers: Headers) -> str:
        ip = (
            headers.get("CF-Connecting-IP")
            or headers.get("X-Real-IP")
            or headers.get("X-Forwarded-For")
        )

        if not ip:
            raise PermissionError("Client IP not found in request headers")

        return ip

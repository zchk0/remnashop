import asyncio
import uuid
from decimal import Decimal
from typing import Any, Final, Union
from uuid import UUID

import orjson
from aiogram import Bot
from fastapi import Request
from httpx import AsyncClient, ConnectError, HTTPStatusError
from loguru import logger

from src.application.dto import (
    PaymentGatewayDto,
    PaymentResultDto,
    TransactionDto,
)
from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.core.config import AppConfig
from src.core.enums import TransactionStatus

from .base import BasePaymentGateway, PaymentStatus, validate_payment_amount


# https://yookassa.ru/developers/
class YookassaGateway(BasePaymentGateway):
    _client: AsyncClient

    API_BASE: Final[str] = "https://api.yookassa.ru"
    PAYMENT_SUBJECT: Final[str] = "service"
    PAYMENT_MODE: Final[str] = "full_payment"

    CONNECT_RETRIES: Final[int] = 3
    CONNECT_RETRY_DELAY: Final[float] = 1.0

    NETWORKS = [
        "77.75.153.0/25",
        "77.75.156.11",
        "77.75.156.35",
        "77.75.154.128/25",
        "185.71.76.0/27",
        "185.71.77.0/27",
        "2a02:5180:0:1509::/64",
        "2a02:5180:0:2655::/64",
        "2a02:5180:0:1533::/64",
        "2a02:5180:0:2669::/64",
    ]

    def __init__(self, gateway: PaymentGatewayDto, bot: Bot, config: AppConfig) -> None:
        super().__init__(gateway, bot, config)

        if not isinstance(self.data.settings, YooKassaGatewaySettingsDto):
            raise TypeError(
                f"Invalid settings type: expected {YooKassaGatewaySettingsDto.__name__}, "
                f"got {type(self.data.settings).__name__}"
            )

        self.settings = self.data.settings
        self._client = self._make_client(
            base_url=self.API_BASE,
            auth=(
                self.settings.shop_id or "",
                self.settings.api_key.get_secret_value() if self.settings.api_key else "",
            ),
        )
        self._web_client = None
        if self.settings.web_shop_id and self.settings.web_api_key:
            self._web_client = self._make_client(
                base_url=self.API_BASE,
                auth=(self.settings.web_shop_id, self.settings.web_api_key.get_secret_value()),
            )

    def _client_for(self, account: str | None) -> AsyncClient:
        if not account or account == self.settings.shop_id:
            return self._client
        if self._web_client is not None and account == self.settings.web_shop_id:
            return self._web_client
        raise ValueError("The original YooKassa shop is not configured")

    async def check_payment(
        self, transaction: TransactionDto, callback_id: str | None = None
    ) -> PaymentStatus:
        payment_id = str(transaction.payment_id)
        response = await self._client_for(transaction.gateway_account).get(
            f"v3/payments/{payment_id}"
        )
        response.raise_for_status()
        data = response.json()
        if data.get("id") != payment_id:
            raise ValueError("YooKassa payment ID does not match the order")
        provider_status = str(data.get("status", ""))
        status = {
            "succeeded": TransactionStatus.COMPLETED,
            "pending": TransactionStatus.PENDING,
            "canceled": TransactionStatus.CANCELED,
        }.get(provider_status)
        method = None
        if status == TransactionStatus.COMPLETED:
            if data.get("paid") is not True:
                raise ValueError("YooKassa did not mark the payment as paid")
            amount = data.get("amount") or {}
            validate_payment_amount(transaction, amount.get("value"), amount.get("currency"))
            method = (data.get("payment_method") or {}).get("type")
        return PaymentStatus(provider_status, status, method)

    async def verify_refund(self, transaction: TransactionDto, refund_id: str) -> str:
        refund_uuid = UUID(refund_id)
        client = self._client_for(transaction.gateway_account)
        response = await client.get(f"v3/refunds/{refund_uuid}")
        response.raise_for_status()
        return self._refund_status(transaction, response.json(), refund_uuid)

    async def refund_payment(self, transaction: TransactionDto) -> str:
        client = self._client_for(transaction.gateway_account)
        response = await client.get(
            "v3/refunds", params={"payment_id": str(transaction.payment_id), "limit": 100}
        )
        response.raise_for_status()
        for refund in response.json().get("items", []):
            if refund.get("status") in {"pending", "succeeded"}:
                # An existing partial refund must be resolved by the operator.
                return self._refund_status(transaction, refund, UUID(refund["id"]))
        key = uuid.uuid5(transaction.payment_id, "full-refund")
        response = await client.post(
            "v3/refunds",
            headers={"Idempotence-Key": str(key)},
            json={
                "payment_id": str(transaction.payment_id),
                "amount": {
                    "value": str(transaction.pricing.final_amount),
                    "currency": transaction.currency.value,
                },
            },
        )
        response.raise_for_status()
        refund = response.json()
        return self._refund_status(transaction, refund, UUID(refund["id"]))

    @staticmethod
    def _refund_status(transaction: TransactionDto, refund: dict[str, Any], refund_id: UUID) -> str:
        if refund.get("id") != str(refund_id) or refund.get("payment_id") != str(
            transaction.payment_id
        ):
            raise ValueError("YooKassa refund does not match the order")
        amount = refund.get("amount") or {}
        validate_payment_amount(transaction, amount.get("value"), amount.get("currency"))
        status = refund.get("status")
        if status not in {"pending", "succeeded", "canceled"}:
            raise ValueError("Unknown YooKassa refund status")
        return str(status)

    async def handle_create_payment(
        self,
        amount: Decimal,
        details: str,
        *,
        payment_method: str | None = None,
        account: str | None = None,
        save_payment_method: bool = False,
    ) -> PaymentResultDto:
        payload = await self._create_payment_payload(str(amount), details)
        if payment_method is not None:
            if payment_method not in self.settings.enabled_methods:
                raise ValueError("Unsupported YooKassa payment method")
            payload["payment_method_data"] = {"type": payment_method}
        if save_payment_method:
            if not self.settings.autopay_enabled:
                raise ValueError("YooKassa automatic renewal is disabled")
            payload["payment_method_data"] = {"type": "bank_card"}
            payload["save_payment_method"] = True
        return await self._submit_checkout(payload, account)

    async def _submit_checkout(
        self, payload: dict[str, Any], account: str | None
    ) -> PaymentResultDto:
        headers = {"Idempotence-Key": str(uuid.uuid4())}
        logger.debug(f"Creating payment payload: {payload}")

        last_connect_error: ConnectError | None = None

        for attempt in range(1, self.CONNECT_RETRIES + 1):
            try:
                response = await self._client_for(account).post(
                    "v3/payments", json=payload, headers=headers
                )
                response.raise_for_status()
                data = orjson.loads(response.content)
                return self._get_payment_data(data)

            except ConnectError as e:
                last_connect_error = e
                logger.warning(
                    f"ConnectError on attempt {attempt}/{self.CONNECT_RETRIES} "
                    f"while creating payment: {e}"
                )
                if attempt < self.CONNECT_RETRIES:
                    await asyncio.sleep(self.CONNECT_RETRY_DELAY * attempt)

            except HTTPStatusError as e:
                logger.error(
                    f"HTTP error creating payment. "
                    f"Status: '{e.response.status_code}', Body: {e.response.text}"
                )
                raise
            except (KeyError, orjson.JSONDecodeError) as e:
                logger.error(f"Failed to parse response. Error: {e}")
                raise
            except Exception as e:
                logger.exception(f"An unexpected error occurred while creating payment: {e}")
                raise

        logger.error(
            f"All {self.CONNECT_RETRIES} attempts to connect to YooKassa failed. "
            f"Last error: {last_connect_error}"
        )
        raise last_connect_error  # type: ignore[misc]

    async def get_saved_method(self, transaction: TransactionDto) -> str | None:
        response = await self._client_for(transaction.gateway_account).get(
            f"v3/payments/{transaction.payment_id}"
        )
        response.raise_for_status()
        data = response.json()
        if data.get("id") != str(transaction.payment_id):
            raise ValueError("YooKassa returned a different payment")
        amount = data.get("amount") or {}
        validate_payment_amount(transaction, amount.get("value"), amount.get("currency"))
        method = data.get("payment_method") or {}
        method_id = method.get("id")
        if (
            data.get("status") == "succeeded"
            and data.get("paid") is True
            and method.get("type") == "bank_card"
            and method.get("saved") is True
            and isinstance(method_id, str)
            and 0 < len(method_id) <= 128
        ):
            return method_id
        return None

    async def charge_saved_method(
        self, seed_order: TransactionDto, charge_id: UUID, method_id: str
    ) -> UUID:
        payload = await self._create_payment_payload(
            str(seed_order.pricing.final_amount), f"Subscription renewal #{seed_order.id}"
        )
        payload.pop("confirmation")
        payload["payment_method_id"] = method_id
        payload["metadata"] = {"remnashop_charge": str(charge_id)}
        response = await self._client_for(seed_order.gateway_account).post(
            "v3/payments", headers={"Idempotence-Key": str(charge_id)}, json=payload
        )
        response.raise_for_status()
        data = response.json()
        if (data.get("metadata") or {}).get("remnashop_charge") != str(charge_id):
            raise ValueError("YooKassa charge does not match the renewal attempt")
        return UUID(str(data.get("id")))

    async def handle_webhook(self, request: Request) -> Union[tuple[UUID, TransactionStatus], None]:
        logger.debug("Received YooKassa webhook request")

        if not self._verify_webhook(request):
            raise PermissionError("Webhook verification failed")

        webhook_data = await self._get_webhook_data(request)
        payment_object: dict = webhook_data.get("object", {})
        if webhook_data.get("event") == "refund.succeeded":
            request.state.payment_provider_id = str(UUID(str(payment_object.get("id"))))
            return UUID(str(payment_object.get("payment_id"))), TransactionStatus.REFUNDED
        payment_id_str = payment_object.get("id")

        if not payment_id_str:
            raise ValueError("Required field 'id' is missing")

        status = payment_object.get("status")
        payment_id = UUID(payment_id_str)

        match status:
            case "succeeded":
                transaction_status = TransactionStatus.COMPLETED
            case "canceled":
                transaction_status = TransactionStatus.CANCELED
            case _:
                raise ValueError(f"Unsupported status: {status}")

        return payment_id, transaction_status

    async def _create_payment_payload(self, amount: str, details: str) -> dict[str, Any]:
        return {
            "amount": {"value": amount, "currency": self.data.currency},
            "confirmation": {"type": "redirect", "return_url": await self._get_bot_redirect_url()},
            "capture": True,
            "description": details,
            "receipt": {
                "customer": {"email": self.data.settings.customer},  # type: ignore[union-attr]
                "items": [
                    {
                        "description": details,
                        "quantity": "1.00",
                        "amount": {"value": amount, "currency": self.data.currency},
                        "vat_code": self.data.settings.vat_code,  # type: ignore[union-attr]
                        "payment_subject": self.PAYMENT_SUBJECT,
                        "payment_mode": self.PAYMENT_MODE,
                    }
                ],
            },
        }

    def _get_payment_data(self, data: dict[str, Any]) -> PaymentResultDto:
        payment_id_str = data.get("id")

        if not payment_id_str:
            raise KeyError("Invalid response from YooKassa API: missing 'id'")

        confirmation: dict = data.get("confirmation", {})
        payment_url = confirmation.get("confirmation_url")

        if not payment_url:
            raise KeyError("Invalid response from YooKassa API: missing 'confirmation_url'")

        return PaymentResultDto(id=UUID(payment_id_str), url=str(payment_url))

    def _verify_webhook(self, request: Request) -> bool:
        ip = self._get_ip(request.headers)

        if not self._is_ip_trusted(ip):
            logger.critical(f"Webhook received from untrusted IP: '{ip}'")
            return False

        return True

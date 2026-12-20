"""Rivara Pay v1 adapter using the fork's established provider contract."""

import re
import time
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlsplit
from uuid import UUID

from app.core.enums import Currency, PaymentGatewayType, TransactionStatus
from app.core.exceptions import PaymentGatewayError
from app.modules.gateways import RivaraPaySettings
from app.modules.transactions.dto import PaymentTextDto, TransactionDto, WebhookRequest
from app.modules.transactions.gateways.base import (
    NOT_PAID,
    PaymentGateway,
    PaymentIntent,
    ProviderPayment,
    WebhookSignal,
)
from app.modules.transactions.gateways.common import hmac_hex, parse_json, safe_equals, to_decimal

API = "https://api.rivarapay.io/api/v1"
METHODS = frozenset({"ALL", "SBP", "CARD_RU", "CARD_INTERNATIONAL", "CRYPTO"})
STATES = {
    "paid": TransactionStatus.PAID,
    "canceled": TransactionStatus.CANCELED,
    "expired": TransactionStatus.FAILED,
}
EVENTS = {f"payment.{key}": key for key in STATES}


def reference(value: object) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise PaymentGatewayError("Invalid Rivara Pay order reference") from None


def provider_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"pi_[A-Za-z0-9]{1,120}", value):
        raise PaymentGatewayError("Invalid Rivara Pay payment identifier")
    return value


def minor_amount(amount: Decimal) -> str:
    cents = amount * 100
    if not cents.is_finite() or cents <= 0 or cents != cents.to_integral_value():
        raise PaymentGatewayError("Rivara Pay requires a positive amount in kopecks")
    return str(int(cents))


class RivaraPayGateway(PaymentGateway[RivaraPaySettings]):
    currency = Currency.RUB
    settings_model = RivaraPaySettings

    @property
    def headers(self) -> dict[str, str]:
        key = self.settings.api_key.get_secret_value()
        if not key.startswith(("test_", "live_")):
            raise PaymentGatewayError("Invalid Rivara Pay API key prefix")
        return {"X-API-Key": key, "Accept": "application/json"}

    @property
    def test_mode(self) -> bool:
        return self.settings.api_key.get_secret_value().startswith("test_")

    @classmethod
    def requires_customer_email(cls: Any, settings: dict[str, str]) -> bool:
        return True

    def is_signed_notification(self, request: WebhookRequest) -> bool:
        return True

    def validate_order(self, order: TransactionDto) -> None:
        if order.gateway_type != PaymentGatewayType.RIVARAPAY or order.currency is not Currency.RUB:
            raise PaymentGatewayError("Invalid Rivara Pay order or currency")
        if self.test_mode and not order.is_test:
            raise PaymentGatewayError("Test Rivara Pay key cannot charge a customer order")

    def validate_response(self, order: TransactionDto, data: dict, expected: str) -> None:
        money = data.get("amount")
        if (
            provider_id(data.get("id")) != expected
            or reference(data.get("merchantOrderId")) != reference(order.idempotency_key)
            or data.get("livemode") is self.test_mode
            or type(data.get("livemode")) is not bool
            or not isinstance(money, dict)
            or not isinstance(money.get("amount"), str)
            or not re.fullmatch(r"[0-9]{1,18}", money["amount"])
            or int(money["amount"]) != int(minor_amount(order.final_price))
            or money.get("currency") != "RUB"
        ):
            raise PaymentGatewayError("Rivara Pay order, amount, currency or mode does not match")

    async def create_payment(self, order: TransactionDto, text: PaymentTextDto) -> PaymentIntent:
        self.validate_order(order)
        if not order.customer_email:
            raise PaymentGatewayError("Rivara Pay requires a customer email")
        merchant_order = reference(order.idempotency_key)
        allowed = {value.strip() for value in (self.settings.rivara_methods or "ALL").split(",")}
        if not allowed or not allowed <= METHODS:
            raise PaymentGatewayError("Invalid Rivara Pay allowed methods")
        payload: dict[str, object] = {
            "amount": minor_amount(order.final_price),
            "currency": "RUB",
            "merchantOrderId": merchant_order,
            "customerEmail": order.customer_email,
            "description": text.description[:500],
            "returnUrl": self._return_url,
        }
        if "ALL" not in allowed:
            payload["allowedMethods"] = sorted(allowed)
        response = await self._http.post(
            f"{API}/payment-intents",
            json=payload,
            headers={**self.headers, "Idempotency-Key": merchant_order},
            timeout=15,
        )
        response.raise_for_status()
        data = parse_json(response.content, "Rivara Pay")
        external = provider_id(data.get("id"))
        self.validate_response(order, data, external)
        url = data.get("checkoutUrl")
        if not isinstance(url, str) or not urlsplit(url).hostname:
            raise PaymentGatewayError("Invalid Rivara Pay checkout URL")
        return PaymentIntent(confirmation_url=url, provider_payment_id=external)

    async def parse_webhook(self, request: WebhookRequest) -> Optional[WebhookSignal]:
        timestamp = request.headers.get("x-timestamp", "")
        signature = request.headers.get("x-signature", "")
        event_id = request.headers.get("x-event-id", "")
        if not re.fullmatch(r"[0-9]{1,12}", timestamp) or abs(time.time() - int(timestamp)) > 300:
            raise PaymentGatewayError("Invalid Rivara Pay webhook timestamp")
        expected = hmac_hex(
            self.settings.webhook_secret.get_secret_value(),
            timestamp.encode("ascii") + b"." + request.body,
        )
        if not re.fullmatch(r"[a-fA-F0-9]{64}", signature) or not safe_equals(
            expected, signature, ignore_case=True
        ):
            raise PaymentGatewayError("Invalid Rivara Pay webhook signature")
        if not event_id or len(event_id) > 200:
            raise PaymentGatewayError("Invalid Rivara Pay event ID")
        data = parse_json(request.body, "Rivara Pay")
        status = EVENTS.get(str(data.get("event_type")))
        if status is None:
            return None
        amount = to_decimal(data.get("amount"))
        if (
            data.get("status") != status
            or data.get("test") is not self.test_mode
            or data.get("currency") != "RUB"
        ):
            raise PaymentGatewayError("Rivara Pay webhook status, currency or mode mismatch")
        if amount is None:
            raise PaymentGatewayError("Invalid Rivara Pay webhook amount")
        minor_amount(amount)
        return WebhookSignal(
            reference=UUID(reference(data.get("order_id"))).hex,
            claims_paid=status == "paid",
            provider_payment_id=provider_id(data.get("payment_id")),
            amount=amount,
            reported_status=None if status == "paid" else STATES[status],
        )

    async def fetch_payment(self, order: TransactionDto, signal: WebhookSignal) -> ProviderPayment:
        self.validate_order(order)
        external = order.external_payment_id or signal.provider_payment_id
        if not external or (signal.provider_payment_id and signal.provider_payment_id != external):
            return NOT_PAID
        if reference(signal.reference) != reference(order.idempotency_key) or (
            signal.amount is not None and signal.amount != order.final_price
        ):
            return NOT_PAID
        response = await self._http.get(
            f"{API}/payment-intents/{provider_id(external)}",
            headers=self.headers,
            timeout=12,
        )
        response.raise_for_status()
        data = parse_json(response.content, "Rivara Pay")
        self.validate_response(order, data, external)
        status = STATES.get(str(data.get("status")).lower())
        return ProviderPayment(
            paid=status is TransactionStatus.PAID,
            status=status,
            amount=order.final_price,
            currency="RUB",
            reference=order.idempotency_key,
            provider_payment_id=external,
        )

    async def confirm_reported(
        self, order: TransactionDto, signal: WebhookSignal
    ) -> Optional[WebhookSignal]:
        payment = await self.fetch_payment(order, signal)
        return (
            signal
            if payment.status is not None and payment.status is signal.reported_status
            else None
        )

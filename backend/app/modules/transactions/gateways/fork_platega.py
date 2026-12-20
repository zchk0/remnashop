"""Platega's provider-managed recurring protocol, separate from one-time orders."""

from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field

from app.core.exceptions import PaymentGatewayError
from app.modules.transactions.gateways.base import PaymentHttpClient, PaymentIntent
from app.modules.transactions.gateways.common import to_decimal

API = "https://api.payplatform.cc"
TIMEOUT_SECONDS = 12


def is_subscription_payment(data: dict) -> bool:
    method = str(data.get("paymentMethod")).strip().casefold()
    return (
        bool(data.get("subscriptionId"))
        or method in {"6", "subscription"}
        or str(data.get("status", "")).startswith("SUBSCRIPTION_")
    )


def subscription_interval(days: int) -> tuple[int, int]:
    if days > 0 and days % 30 == 0 and days // 30 <= 12:
        return 3, days // 30
    if days > 0 and days % 365 == 0 and days // 365 <= 3:
        return 4, days // 365
    if 1 <= days <= 31:
        return 1, days
    if days > 0 and days % 7 == 0 and days // 7 <= 4:
        return 2, days // 7
    raise ValueError("This duration is not supported by Platega subscriptions")


class SubscriptionReceipt(BaseModel):
    id: UUID
    status: str
    description: Optional[str] = None
    amount: Decimal
    currency: str = Field(alias="currencyCode")
    count: int = Field(alias="intervalCount")
    unit: str = Field(alias="intervalUnit")
    next_charge_at: Optional[AwareDatetime] = Field(default=None, alias="nextChargeAt")


class PlategaSubscriptions:
    def __init__(self, http: PaymentHttpClient, merchant_id: str, api_key: str) -> None:
        self.http = http
        self.headers = {"X-MerchantId": merchant_id, "X-Secret": api_key}

    async def create(
        self,
        *,
        price: Decimal,
        days: int,
        description: str,
        user_id: int,
        telegram_id: Optional[int],
        email: Optional[str],
    ) -> PaymentIntent:
        if not price.is_finite() or price <= 0 or price != price.to_integral_value():
            raise ValueError("Platega subscriptions require a positive integer RUB amount")
        if user_id <= 0 or (not email and (telegram_id is None or telegram_id <= 0)):
            raise ValueError("Platega subscriptions require a stable customer identity")
        unit, count = subscription_interval(days)
        body = {
            "paymentMethod": 6,
            "paymentDetails": {
                "amount": int(price),
                "currency": "RUB",
                "interval": unit,
                "intervalCount": count,
            },
            "description": description,
            "metadata": {
                "userId": str(user_id),
                "user_email": email or f"{telegram_id}@telegram.org",
            },
        }
        # A timeout here is ambiguous. Creation is never retried automatically.
        response = await self.http.post(
            f"{API}/transaction/process",
            json=body,
            headers=self.headers,
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("paymentMethod") not in {"Subscription", 6, "6"}:
            raise PaymentGatewayError("Platega did not return a subscription")
        return PaymentIntent(
            provider_payment_id=str(UUID(data["transactionId"])),
            confirmation_url=data["redirect"],
        )

    async def read(self, provider_id: UUID) -> SubscriptionReceipt:
        response = await self.http.get(
            f"{API}/subscription/{provider_id}",
            headers=self.headers,
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        receipt = SubscriptionReceipt.model_validate_json(response.content)
        if receipt.id != provider_id:
            raise PaymentGatewayError("Platega subscription ID mismatch")
        return receipt

    async def charge_status(self, payment_id: UUID, subscription_id: UUID, price: str) -> str:
        response = await self.http.get(
            f"{API}/transaction/{payment_id}",
            headers=self.headers,
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        details = data.get("paymentDetails")
        if (
            UUID(str(data.get("id"))) != payment_id
            or not is_subscription_payment(data)
            or (data.get("subscriptionId") and UUID(data["subscriptionId"]) != subscription_id)
            or not isinstance(details, dict)
            or details.get("currency") != "RUB"
            or to_decimal(details.get("amount")) != Decimal(price)
        ):
            raise PaymentGatewayError("Platega charge does not match the mandate")
        status = data.get("status")
        if status not in {"CONFIRMED", "CANCELED", "CHARGEBACKED"}:
            raise PaymentGatewayError("Platega charge status is not final")
        return str(status)

    async def cancel(self, provider_id: UUID) -> None:
        response = await self.http.post(
            f"{API}/subscription/{provider_id}/cancel",
            headers=self.headers,
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        result = response.json()
        if UUID(result["subscriptionId"]) != provider_id or result["status"].lower() != "cancelled":
            raise PaymentGatewayError("Platega did not confirm cancellation")

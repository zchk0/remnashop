from typing import Final, Optional

import orjson

from app.core.enums import Currency, TransactionStatus
from app.core.exceptions import PaymentGatewayError
from app.modules.gateways import PlategaSettings
from app.modules.transactions.dto import PaymentTextDto, TransactionDto, WebhookRequest
from app.modules.transactions.gateways.base import (
    NOT_PAID,
    PaymentGateway,
    PaymentIntent,
    ProviderPayment,
    WebhookSignal,
    amount_to_float,
)
from app.modules.transactions.gateways.common import (
    PROVIDER_API_TIMEOUT_S,
    parse_json,
    safe_equals,
    to_decimal,
)
from app.modules.transactions.gateways.fork_payments import verified_reference
from app.modules.transactions.gateways.fork_platega import (
    PlategaSubscriptions,
    is_subscription_payment,
)

_API_BASE: Final[str] = "https://app.platega.io"
_SINGLE_METHOD_ENDPOINT: Final[str] = "transaction/process"
_MULTI_METHOD_ENDPOINT: Final[str] = "v2/transaction/process"
_PAID_STATUS: Final[str] = "CONFIRMED"
_CHARGEBACK_STATUS: Final[str] = "CHARGEBACKED"
_REPORTED_STATUSES: Final[dict[str, TransactionStatus]] = {
    "CANCELED": TransactionStatus.CANCELED,
    _CHARGEBACK_STATUS: TransactionStatus.REFUNDED,
}


# Docs: https://docs.platega.io/
class PlategaGateway(PaymentGateway[PlategaSettings]):
    settings_model = PlategaSettings
    currency = Currency.RUB

    @property
    def subscriptions(self) -> PlategaSubscriptions:
        return PlategaSubscriptions(
            self._http, self.settings.merchant_id, self.settings.api_key.get_secret_value()
        )

    def _headers(self) -> dict[str, str]:
        return {
            "X-MerchantId": self.settings.merchant_id,
            "X-Secret": self.settings.api_key.get_secret_value(),
        }

    @classmethod
    def requires_customer_email(cls, settings: dict[str, str]) -> bool:
        return True

    async def create_payment(self, order: TransactionDto, text: PaymentTextDto) -> PaymentIntent:
        payment_method = self.settings.payment_method
        if payment_method and int(payment_method) == 6:
            raise PaymentGatewayError("Recurring Platega requires a separate mandate")
        payload: dict[str, object] = {
            "paymentDetails": {
                "amount": amount_to_float(order.final_price),
                "currency": order.currency.value,
            },
            "description": text.description,
            "payload": order.idempotency_key,
            "return": self._return_url,
            "failedUrl": self._return_url,
            # Required for some merchant categories; without it antifraud is off.
            "metadata": {"userId": str(order.user_id), "user_email": order.customer_email},
        }
        endpoint = _SINGLE_METHOD_ENDPOINT
        if payment_method:
            payload["paymentMethod"] = int(payment_method)
        else:
            endpoint = _MULTI_METHOD_ENDPOINT

        response = await self._http.post(
            f"{_API_BASE}/{endpoint}", json=payload, headers=self._headers()
        )
        response.raise_for_status()
        data = orjson.loads(response.content)

        transaction_id = data.get("transactionId")
        if not transaction_id:
            raise PaymentGatewayError("Platega response missing 'transactionId'")
        payment_url = data.get("redirect") or data.get("url")
        if not payment_url:
            raise PaymentGatewayError("Platega response missing 'redirect'/'url'")
        return PaymentIntent(
            confirmation_url=str(payment_url), provider_payment_id=str(transaction_id)
        )

    async def parse_webhook(self, request: WebhookRequest) -> Optional[WebhookSignal]:
        merchant_id = request.headers.get("x-merchantid", "")
        secret = request.headers.get("x-secret", "")
        if not (
            safe_equals(merchant_id, self.settings.merchant_id)
            and safe_equals(secret, self.settings.api_key.get_secret_value())
        ):
            raise PaymentGatewayError("Invalid Platega webhook credentials")

        data = parse_json(request.body, "Platega")

        if is_subscription_payment(data):
            # The stock one-time hook cannot acknowledge or apply a mandate event.
            raise PaymentGatewayError("Platega subscription events require the recurring handler")
        transaction_id = data.get("id")
        if not transaction_id:
            raise PaymentGatewayError("Platega webhook missing 'id'")
        return WebhookSignal(
            reference="",
            claims_paid=data.get("status") == _PAID_STATUS,
            provider_payment_id=str(transaction_id),
            reported_status=_REPORTED_STATUSES.get(str(data.get("status"))),
            is_chargeback=data.get("status") == _CHARGEBACK_STATUS,
        )

    async def fetch_payment(self, order: TransactionDto, signal: WebhookSignal) -> ProviderPayment:
        if not order.external_payment_id:
            return NOT_PAID
        response = await self._http.get(
            f"{_API_BASE}/transaction/{order.external_payment_id}",
            headers=self._headers(),
            timeout=PROVIDER_API_TIMEOUT_S,
        )
        response.raise_for_status()
        data = orjson.loads(response.content)
        details = data.get("paymentDetails") or {}

        reference = verified_reference(order, signal, data, platega=True)
        if reference is None:
            return NOT_PAID
        return ProviderPayment(
            paid=data.get("status") == _PAID_STATUS,
            amount=to_decimal(details.get("amount")),
            currency=details.get("currency"),
            reference=reference,
            provider_payment_id=str(data.get("id") or order.external_payment_id),
        )

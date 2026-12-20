"""Confirmation rules for the two providers whose 0075 payment_id was their own UUID."""

from typing import Optional
from uuid import UUID

from app.modules.transactions.dto import TransactionDto
from app.modules.transactions.gateways.base import WebhookSignal
from app.modules.transactions.gateways.common import to_decimal
from app.modules.transactions.gateways.fork_platega import is_subscription_payment


def _provider_details(
    order: TransactionDto, data: dict, platega: bool, legacy: bool
) -> Optional[dict]:
    provider_id = order.external_payment_id
    if platega:
        if is_subscription_payment(data):
            return None
        details = data.get("paymentDetails")
        reference = data.get("payload")
        if legacy and reference not in (None, "", provider_id):
            return None
    else:
        if "isTest" in data or legacy:
            if data.get("isTest") is not order.is_test:
                return None
        details = data
        # The old Valutix client generated a separate externalId and never stored it.
        reference = data.get("externalId")

    if not legacy and reference != order.idempotency_key:
        return None
    return details


def verified_reference(
    order: TransactionDto,
    signal: WebhookSignal,
    data: dict,
    *,
    platega: bool,
) -> Optional[str]:
    provider_id = order.external_payment_id
    if not provider_id or data.get("id") != provider_id:
        return None
    if signal.provider_payment_id is not None and signal.provider_payment_id != provider_id:
        return None
    if order.is_recurring:
        return None

    # Only the 0075 importer uses a zero lifetime and copies the gateway UUID
    # to both fields. A new order must still match its original checkout reference.
    legacy = order.created_at == order.expires_at and order.idempotency_key == provider_id
    if legacy:
        try:
            if str(UUID(provider_id)) != provider_id:
                return None
        except ValueError:
            return None

    details = _provider_details(order, data, platega, legacy)
    if not isinstance(details, dict) or to_decimal(details.get("amount")) != order.final_price:
        return None
    if str(details.get("currency")).upper() != order.currency.value:
        return None
    return order.idempotency_key

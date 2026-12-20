from decimal import Decimal
from time import time
from uuid import UUID, uuid4

import orjson
import pytest
from sqlalchemy import update

from app.core.db.models.transaction import Transaction
from app.core.enums import PaymentGatewayType, TransactionStatus
from app.core.exceptions import PaymentGatewayError
from app.modules.transactions import fulfillment
from app.modules.transactions.gateways.base import NOT_PAID
from app.modules.transactions.gateways.common import hmac_hex
from app.modules.transactions.gateways.factory import PaymentGatewayFactory
from app.modules.transactions.gateways.fork_rivarapay import RivaraPayGateway
from tests.modules.transactions.gateways.support import (
    PAYMENT_TEXT,
    RETURN_URL,
    WEBHOOK_URL,
    HttpRecorder,
    json_response,
    make_order,
    webhook,
)
from tests.modules.transactions.test_check_payment import _order


def setup(http, *, mode="live", methods=None):
    settings = {"api_key": f"{mode}_fixture", "webhook_secret": "fixture-webhook"}
    if methods:
        settings["rivara_methods"] = methods
    return RivaraPayGateway(
        settings=settings,
        webhook_url=WEBHOOK_URL,
        return_url=RETURN_URL,
        http=http.client,
    )


def order_fixture(**changes):
    return make_order(
        gateway_type=PaymentGatewayType.RIVARAPAY,
        idempotency_key=uuid4().hex,
        external_payment_id="pi_fixture",
        customer_email="buyer@example.invalid",
        **changes,
    )


def receipt(order, **changes):
    return {
        "id": "pi_fixture",
        "merchantOrderId": str(UUID(order.idempotency_key)),
        "livemode": True,
        "amount": {"amount": "50000", "currency": "RUB"},
        "checkoutUrl": "https://checkout.example.invalid/payment",
        "status": "paid",
        **changes,
    }


def signed(order, *, status="paid", amount="500", timestamp=None):
    timestamp = timestamp or str(int(time()))
    body = orjson.dumps(
        {
            "order_id": str(UUID(order.idempotency_key)),
            "payment_id": "pi_fixture",
            "event_type": f"payment.{status}",
            "status": status,
            "test": False,
            "amount": amount,
            "currency": "RUB",
        }
    )
    return webhook(
        body,
        {
            "X-Timestamp": timestamp,
            "X-Event-Id": "fixture-event",
            "X-Signature": hmac_hex("fixture-webhook", timestamp.encode() + b"." + body),
        },
    )


async def test_rivara_checkout_preserves_idempotency_price_and_allowed_methods():
    order = order_fixture()
    http = HttpRecorder(json_response(receipt(order)))
    intent = await setup(http, methods="SBP,CRYPTO").create_payment(order, PAYMENT_TEXT)
    assert intent.provider_payment_id == "pi_fixture"
    assert http.last.url.path == "/api/v1/payment-intents"
    assert http.last.headers["Idempotency-Key"] == str(UUID(order.idempotency_key))
    assert http.last_json()["amount"] == "50000"
    assert http.last_json()["allowedMethods"] == ["CRYPTO", "SBP"]
    with pytest.raises(PaymentGatewayError, match="Test Rivara Pay"):
        await setup(http, mode="test").create_payment(order, PAYMENT_TEXT)
    assert len(http.requests) == 1


async def test_rivara_confirmed_payment_requires_signature_then_independent_match():
    order = order_fixture()
    http = HttpRecorder(json_response(receipt(order)))
    gateway = setup(http)
    signal = await gateway.parse_webhook(signed(order))
    assert signal and signal.claims_paid
    assert (await gateway.confirm(order, signal)).amount == Decimal(500)
    assert http.last.url.path == "/api/v1/payment-intents/pi_fixture"
    assert (await gateway.check_payment(order)).paid
    with pytest.raises(PaymentGatewayError, match="timestamp"):
        await gateway.parse_webhook(signed(order, timestamp=str(int(time()) - 301)))
    raw = signed(order)
    with pytest.raises(PaymentGatewayError, match="signature"):
        await gateway.parse_webhook(webhook(raw.body + b" ", raw.headers))
    mismatched = await gateway.parse_webhook(signed(order, amount="499.99"))
    assert await gateway.fetch_payment(order, mismatched) is NOT_PAID
    assert len(http.requests) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"livemode": False},
        {"merchantOrderId": str(uuid4())},
        {"id": "pi_different"},
        {"amount": {"amount": "49999", "currency": "RUB"}},
        {"amount": {"amount": "50000", "currency": "USD"}},
    ],
)
async def test_rivara_rejects_mismatched_independent_status(changes):
    order = order_fixture()
    http = HttpRecorder(json_response(receipt(order, **changes)))
    with pytest.raises(PaymentGatewayError, match="does not match"):
        await setup(http).check_payment(order)


async def test_rivara_canceled_notification_cannot_override_a_paid_receipt():
    order = order_fixture()
    paid = setup(HttpRecorder(json_response(receipt(order))))
    signal = await paid.parse_webhook(signed(order, status="canceled"))
    assert signal.reported_status is TransactionStatus.CANCELED
    assert await paid.confirm_reported(order, signal) is None
    canceled = setup(HttpRecorder(json_response(receipt(order, status="canceled"))))
    assert await canceled.confirm_reported(order, signal) == signal


async def test_native_webhook_recovers_an_order_before_external_id_is_saved(
    client,
    transaction_repository,
    session,
    uow,
    user_id,
    plan_id,
    monkeypatch,
):
    order = await _order(
        transaction_repository,
        uow,
        user_id=user_id,
        plan_id=plan_id,
        gateway_type=PaymentGatewayType.RIVARAPAY,
    )
    async with uow:
        await session.execute(
            update(Transaction)
            .where(Transaction.id == order.id)
            .values(idempotency_key=uuid4().hex)
        )
        order = await transaction_repository.get_by_id(order.id)
    assert order.external_payment_id is None and len(order.idempotency_key) == 32
    http = HttpRecorder(json_response(receipt(order)))
    adapter = setup(http)
    native_factory = PaymentGatewayFactory.build
    dispatches = []

    def build(self, gateway_type, settings, return_url=None):
        if gateway_type is PaymentGatewayType.RIVARAPAY:
            return adapter
        return native_factory(self, gateway_type, settings, return_url)

    async def dispatch(_, current):
        dispatches.append(current.id)

    monkeypatch.setattr(PaymentGatewayFactory, "build", build)
    monkeypatch.setattr(fulfillment, "dispatch_fulfillment", dispatch)
    notice = signed(order)
    for _ in range(2):
        result = await client.post(
            "/api/v1/payments/rivarapay", content=notice.body, headers=notice.headers
        )
        assert result.status_code == 200, result.text
    async with uow:
        paid = await transaction_repository.get_by_id(order.id)
        assert paid.status is TransactionStatus.PAID and paid.external_payment_id == "pi_fixture"
    assert dispatches == [order.id] and len(http.requests) == 1

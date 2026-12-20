"""Exercise the actual pilot gateway adapters with no provider credentials."""

from uuid import uuid4

import pytest
from sqlalchemy import update

from app.core.db.models.transaction import Transaction
from app.core.enums import PaymentGatewayType, TransactionStatus
from app.core.utils.time import datetime_now
from app.modules.transactions.gateways.base import WebhookSignal
from app.modules.transactions.gateways.platega import PlategaGateway
from app.modules.transactions.gateways.valutix import ValutixGateway
from tests.modules.transactions.gateways.support import (
    RETURN_URL,
    WEBHOOK_URL,
    HttpRecorder,
    json_response,
    make_order,
)
from tests.modules.transactions.test_check_payment import _order


def payment_details(scenario):
    amounts = {"amount": "500.00", "currency": "RUB"}
    if scenario == "wrong_currency":
        amounts["currency"] = "USD"
    elif scenario == "missing_currency":
        del amounts["currency"]
    elif scenario == "missing_amount":
        del amounts["amount"]
    elif scenario in {"under", "over", "nan"}:
        amounts["amount"] = {"under": "499.99", "over": "501", "nan": "NaN"}[scenario]
    return amounts


def response(platega, legacy, scenario, pid, order):
    amounts = payment_details(scenario)
    settings = {"api_key": "test"}
    body = {"id": pid}
    if platega:
        cls = PlategaGateway
        settings["merchant_id"] = "test"
        body.update(status="CONFIRMED", paymentDetails=amounts)
        if not legacy:
            body["payload"] = order.idempotency_key
        if scenario == "wrong_mode":
            body["paymentMethod"] = 6
        if scenario == "bad_reference":
            body["payload"] = "unrelated"
    else:
        cls = ValutixGateway
        body.update(
            **amounts,
            status="COMPLETED",
            isTest=scenario == "wrong_mode",
            externalId=str(uuid4()) if legacy else order.idempotency_key,
        )
        if scenario == "bad_reference":
            if legacy:
                del body["isTest"]
            else:
                body["externalId"] = "unrelated"
    if scenario == "missing_id":
        del body["id"]
    if scenario == "wrong_id":
        body["id"] = str(uuid4())
    if scenario == "pending":
        body["status"] = "PENDING"
    return cls, settings, body


@pytest.mark.parametrize("platega", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize(
    "scenario",
    [
        "paid",
        "pending",
        "wrong_id",
        "missing_id",
        "other_signal",
        "wrong_currency",
        "missing_currency",
        "under",
        "over",
        "nan",
        "missing_amount",
        "wrong_mode",
        "bad_reference",
    ],
)
async def test_payment_binding(platega, legacy, scenario):
    pid = str(uuid4())
    now = datetime_now()
    order = make_order(
        gateway_type=PaymentGatewayType.PLATEGA if platega else PaymentGatewayType.VALUTIX,
        status=TransactionStatus.CANCELED,
        created_at=now,
        external_payment_id=pid,
        **({"expires_at": now, "idempotency_key": pid} if legacy else {}),
    )
    cls, settings, body = response(platega, legacy, scenario, pid, order)
    http = HttpRecorder(json_response(body))
    gateway = cls(
        settings=settings, webhook_url=WEBHOOK_URL, return_url=RETURN_URL, http=http.client
    )
    signal = WebhookSignal(
        reference="",
        claims_paid=True,
        provider_payment_id=str(uuid4()) if scenario == "other_signal" else pid,
    )
    assert (await gateway.confirm(order, signal) is not None) == (scenario == "paid")
    assert (await gateway.check_payment(order) is not None) == (
        scenario in {"paid", "other_signal"}
    )
    assert http.last.url.path.endswith("/" + pid)


@pytest.mark.parametrize("gateway", [PaymentGatewayType.PLATEGA, PaymentGatewayType.VALUTIX])
async def test_imported_pending_order_survives_expiry_sweep(
    gateway, transaction_repository, uow, user_id, plan_id
):
    order = await _order(
        transaction_repository, uow, user_id=user_id, plan_id=plan_id, gateway_type=gateway
    )
    provider_id = str(uuid4())
    async with uow:
        await transaction_repository.session.execute(
            update(Transaction)
            .where(Transaction.id == order.id)
            .values(
                expires_at=Transaction.created_at,
                external_payment_id=provider_id,
                idempotency_key=provider_id,
            )
        )
    async with uow:
        cutoff = datetime_now()
        assert order.id not in {
            pending.id for pending in await transaction_repository.list_expired_pending(cutoff)
        }
        assert await transaction_repository.cancel_expired_pending(cutoff, [order.id]) == []
        persisted = await transaction_repository.get_by_id(order.id)
        assert persisted.status is TransactionStatus.PENDING

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.core.db.models.bot_settings import BotSettings
from app.core.db.models.transaction import Transaction
from app.core.enums import PaymentGatewayType, TransactionStatus
from app.core.exceptions import ConflictError
from app.modules.plans.dto import SetPlanDurationDto
from app.modules.settings.dto import UpdateShopSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.dto import CheckTransactionPaymentDto
from app.modules.transactions.gateways.platega import PlategaGateway
from app.modules.transactions.gateways.valutix import ValutixGateway
from tests.fakes.dispatch import RecordingDispatch
from tests.fakes.events import RecordingEventPublisher
from tests.modules.transactions.gateways.support import (
    RETURN_URL,
    WEBHOOK_URL,
    HttpRecorder,
    json_response,
)
from tests.modules.transactions.test_check_payment import _order, _use_case
from tests.modules.transactions.test_usecases import _make_unlimited, _seed_subscription


@pytest.mark.parametrize("kind", [PaymentGatewayType.PLATEGA, PaymentGatewayType.VALUTIX])
async def test_late_payment_once(
    kind, session, transaction_repository, user_repository, uow, admin_actor, user_id, plan_id
):
    order = await _order(
        transaction_repository, uow, user_id=user_id, plan_id=plan_id, gateway_type=kind
    )
    pid = str(uuid4())
    async with uow:
        await session.execute(
            update(Transaction)
            .where(Transaction.id == order.id)
            .values(
                status=TransactionStatus.CANCELED,
                external_payment_id=pid,
                idempotency_key=pid,
                expires_at=Transaction.created_at,
            )
        )
    if kind == PaymentGatewayType.VALUTIX:
        cls = ValutixGateway
        body = {
            "id": pid,
            "isTest": False,
            "status": "COMPLETED",
            "amount": "500",
            "currency": "RUB",
            "externalId": str(uuid4()),
        }
        settings = {"api_key": "test"}
    else:
        cls = PlategaGateway
        body = {
            "id": pid,
            "status": "CONFIRMED",
            "paymentDetails": {"amount": 500, "currency": "RUB"},
        }
        settings = {"merchant_id": "test", "api_key": "test"}
    http = HttpRecorder(json_response(body))
    gateway = cls(
        settings=settings, webhook_url=WEBHOOK_URL, return_url=RETURN_URL, http=http.client
    )
    events, dispatch = RecordingEventPublisher(), RecordingDispatch()
    use_case = _use_case(
        gateway, session, transaction_repository, user_repository, uow, events, dispatch
    )
    data = CheckTransactionPaymentDto(transaction_id=order.id, client_ip="127.0.0.1")
    result = await use_case(admin_actor, data)
    assert result.paid and result.transaction.order.status == TransactionStatus.PAID
    with pytest.raises(ConflictError):
        await use_case(admin_actor, data)
    assert [m["idempotency_key"] for m in dispatch.messages] == [pid]
    assert len(events.events) == 1


async def test_device_quote_uses_telegram_pricing(
    client, user_id, plan, session, gateway_repository, uow, monkeypatch
):
    monkeypatch.setenv("PILOT_DEVICE_KEY", "offline")
    kind = PaymentGatewayType.YOOKASSA
    async with uow:
        await session.merge(BotSettings(id=1, username="pilot_example_bot"))
        await gateway_repository.update_settings(
            kind, {"shop_id": "123", "api_key": "test", "min_amount": "600"}
        )
        await gateway_repository.set_active(kind, True)
        await gateway_repository.set_channels(kind, telegram_enabled=True, cabinet_enabled=False)
        await gateway_repository.set_markup(kind, None, Decimal("10"))
        await gateway_repository.set_recommended(kind, None)
    endpoint = "/internal/device-quotes"
    payload = {"user_id": user_id, "plan_id": plan.id, "days": [30], "purchase": "NEW"}
    assert (await client.post(endpoint, json=payload)).status_code == 403
    response = await client.post(
        endpoint, json=payload, headers={"Authorization": "Bearer offline"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["username"] == "pilot_example_bot"
    (row,) = data["methods"]["30"]
    assert row["is_recommended"] and row["currency"] == "RUB"
    (option,) = row["options"]
    assert Decimal(row["final_amount"]) == Decimal(option["final_amount"]) == 600
    assert Decimal(option["plan_amount"]) == 500
    assert Decimal(option["markup_amount"]) == 50
    assert Decimal(option["min_amount_raise"]) == 50


@pytest.mark.parametrize("purchase", ["NEW", "RENEW", "CHANGE"])
async def test_device_quote_batch(
    client,
    user_id,
    plan,
    plan_repository,
    session,
    subscription_repository,
    gateway_repository,
    uow,
    monkeypatch,
    purchase,
):
    monkeypatch.setenv("PILOT_DEVICE_KEY", "offline")
    kind = PaymentGatewayType.YOOKASSA
    async with uow:
        await session.merge(BotSettings(id=1, username="pilot_example_bot"))
        await gateway_repository.update_settings(kind, {"shop_id": "123", "api_key": "test"})
        await gateway_repository.set_active(kind, True)
        await gateway_repository.set_channels(kind, telegram_enabled=True, cabinet_enabled=False)
        await gateway_repository.set_markup(kind, None, Decimal("10"))
        await plan_repository.set_durations(
            plan.id,
            [
                SetPlanDurationDto(days=30, order_index=0, base_price=Decimal("500")),
                SetPlanDurationDto(days=90, order_index=1, base_price=Decimal("1200")),
            ],
        )
        await SettingsRepository(session).update_shop_settings(
            UpdateShopSettingsDto(
                plan_change_credit_enabled=False,
                fields_set=frozenset({"plan_change_credit_enabled"}),
            )
        )
        target = None
        if purchase != "NEW":
            target = await _seed_subscription(
                subscription_repository,
                user_id=user_id,
                remnawave_user_id=81827,
                plan_id=plan.id if purchase == "RENEW" else plan.id + 100,
            )
    calls = 0
    original = CheckoutPricer.load_purchasable_plans

    async def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(CheckoutPricer, "load_purchasable_plans", counted)
    endpoint = "/internal/device-quotes"
    payload = {
        "user_id": user_id,
        "plan_id": plan.id,
        "days": [30, 90, 30],
        "purchase": purchase,
        "target": target,
    }
    headers = {"Authorization": "Bearer offline"}
    response = await client.post(endpoint, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()["methods"]
    assert calls == 1
    assert set(result) == {"30", "90"}
    assert Decimal(result["30"][0]["final_amount"]) == 550
    assert Decimal(result["90"][0]["final_amount"]) == 1320
    valid = {k: v for k, v in payload.items() if k != "user_id"}
    missing = {**valid, "plan_id": plan.id + 999999}
    batch = {"user_id": user_id, "plans": [missing, valid]}
    assert (await client.post(endpoint, json=batch)).status_code == 403
    combined = await client.post(endpoint, json=batch, headers=headers)
    assert combined.status_code == 200, combined.text
    assert combined.json()["cacheable"] is False
    success = await client.post(endpoint, json={**batch, "plans": [valid]}, headers=headers)
    assert success.json()["cacheable"] is True
    assert success.json()["plans"][str(plan.id)] == response.json()
    assert combined.json()["plans"] == {
        str(plan.id): response.json(),
        str(missing["plan_id"]): {"username": None, "methods": {}},
    }
    for bad in ([], [valid, valid], [valid] * 101):
        invalid = await client.post(endpoint, json={**batch, "plans": bad}, headers=headers)
        assert invalid.status_code == 422
    if purchase == "RENEW":
        async with uow:
            await _make_unlimited(subscription_repository, target)
        unavailable = await client.post(
            endpoint, json={**payload, "purchase": "CHANGE"}, headers=headers
        )
        assert unavailable.status_code == 200
        assert unavailable.json() == {"username": None, "methods": {}}
    if purchase == "CHANGE":
        refused = await client.post(
            endpoint, json={**payload, "target": target + 1000}, headers=headers
        )
        assert refused.status_code == 400

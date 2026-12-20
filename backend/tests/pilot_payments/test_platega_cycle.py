from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ReadTimeout
from sqlalchemy.exc import IntegrityError

from app.core.db.models.recurring_payment import RecurringPayment
from app.core.enums import (
    FulfillmentHold,
    LegalAcceptanceTrigger,
    LegalDocumentKind,
    PaymentGatewayType,
    PlanType,
    PurchaseType,
    TransactionStatus,
)
from app.core.utils.time import datetime_now
from app.modules.legal.dto import CreateLegalRevisionDto
from app.modules.plans.dto import CreatePlanDto, SetPlanDurationDto, UpdatePlanDto
from app.modules.settings.dto import UpdateAccessSettingsDto
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.transactions.gateways import fork_platega_autopay
from app.modules.transactions.gateways.base import PaymentIntent
from app.modules.transactions.gateways.fork_platega import PlategaSubscriptions, SubscriptionReceipt
from tests.modules.subscriptions.factories import create_subscription

PATH = "/internal/platega-autopay"
HOOK = "/api/v1/payments/PLATEGA"
OWNER = 880120001
BOT_HEADERS = {"Authorization": "Bearer pilot-key"}
WEBHOOK_HEADERS = {"X-MerchantId": "fixture-merchant", "X-Secret": "fixture-secret"}


@pytest.fixture
async def sandbox(
    monkeypatch,
    uow,
    plan,
    subscription_repository,
    user_repository,
    gateway_repository,
    settings_repository,
):
    monkeypatch.setenv("PILOT_DEVICE_KEY", "pilot-key")
    monkeypatch.setenv("PILOT_PLATEGA_AUTOPAY", "1")
    target = await create_subscription(
        subscription_repository,
        user_repository,
        telegram_id=OWNER,
        remnawave_user_id=801,
        plan_id=plan.id,
    )
    async with uow:
        await settings_repository.update_access_settings(
            UpdateAccessSettingsDto(payments_enabled=True)
        )
        gateway = PaymentGatewayType.PLATEGA
        await gateway_repository.update_settings(
            gateway,
            {"merchant_id": "fixture-merchant", "api_key": "fixture-secret"},
        )
        await gateway_repository.set_active(gateway, True)
        await gateway_repository.set_channels(gateway, True, False)
    state = SimpleNamespace(
        target=target,
        provider_id=uuid4(),
        payment=uuid4(),
        price=Decimal(0),
        provider_status="Pending",
        charge_status="CONFIRMED",
        created=0,
        cancelled=0,
        dispatched=[],
    )

    async def create(_self, **details):
        state.created += 1
        state.price = details["price"]
        assert details["telegram_id"] == OWNER
        assert details["days"] == 30
        return PaymentIntent(
            provider_payment_id=str(state.provider_id),
            confirmation_url="https://billing.example/setup",
        )

    async def read(_self, provider_id):
        assert provider_id == state.provider_id
        return SubscriptionReceipt(
            id=provider_id,
            status=state.provider_status,
            amount=state.price,
            currencyCode="RUB",
            intervalUnit="Month",
            intervalCount=1,
        )

    async def charge_status(_self, payment_id, provider_id, price):
        assert payment_id == state.payment and provider_id == state.provider_id
        assert Decimal(price) == state.price
        return state.charge_status

    async def cancel(_self, provider_id):
        assert provider_id == state.provider_id
        state.cancelled += 1
        state.provider_status = "Cancelled"

    async def record_dispatch(_target, order):
        state.dispatched.append(order)

    monkeypatch.setattr(PlategaSubscriptions, "create", create)
    monkeypatch.setattr(PlategaSubscriptions, "read", read)
    monkeypatch.setattr(PlategaSubscriptions, "charge_status", charge_status)
    monkeypatch.setattr(PlategaSubscriptions, "cancel", cancel)
    monkeypatch.setattr(fork_platega_autopay, "dispatch_fulfillment", record_dispatch)
    return state


async def bot(client, action, actor=OWNER, **fields):
    return await client.post(
        PATH, headers=BOT_HEADERS, json={"telegram_id": actor, "action": action, **fields}
    )


def charge(sandbox, status="CONFIRMED"):
    return {
        "id": str(sandbox.payment),
        "subscriptionId": str(sandbox.provider_id),
        "amount": str(sandbox.price),
        "currency": "RUB",
        "status": status,
        "paymentMethod": 6,
    }


async def test_platega_enrollment_late_capture_and_cancellation(
    client,
    sandbox,
    uow,
    session,
    transaction_repository,
):
    assert (
        await client.post(PATH, json={"action": "list", "telegram_id": OWNER})
    ).status_code == 403
    listed = await bot(client, "list")
    assert [row["id"] for row in listed.json()["options"]] == [sandbox.target.id]
    offered = await bot(client, "offer", target=sandbox.target.id)
    assert offered.status_code == 200, offered.text
    offer = offered.json()
    key = offer["id"]
    assert Decimal(offer["price"]) > 0 and offer["days"] == 30
    assert (await bot(client, "accept", key=key, actor=OWNER + 1)).status_code == 404
    assert sandbox.created == 0
    start = await bot(client, "accept", key=key)
    assert start.status_code == 200, start.text
    assert start.json()["checkout_url"] == "https://billing.example/setup"
    assert (await bot(client, "accept", key=key)).json() == start.json()
    assert sandbox.created == 1
    assert (await bot(client, "offer", target=sandbox.target.id)).status_code == 409

    async with uow:
        with pytest.raises(IntegrityError, match="Stop Platega"):
            async with session.begin_nested():
                session.add(
                    RecurringPayment(
                        subscription_id=sandbox.target.id,
                        enabled=True,
                        next_attempt_at=datetime.now(timezone.utc),
                    )
                )
                await session.flush()

    sandbox.provider_status = "Active"
    assert (await client.post(HOOK, json=charge(sandbox))).status_code == 502
    wrong = {**charge(sandbox), "amount": "0.01", "currency": "USD"}
    assert (await client.post(HOOK, headers=WEBHOOK_HEADERS, json=wrong)).status_code == 502
    assert not sandbox.dispatched
    active = {"id": str(sandbox.provider_id), "status": "SUBSCRIPTION_ACTIVATED"}
    assert (await client.post(HOOK, headers=WEBHOOK_HEADERS, json=active)).status_code == 200
    assert not sandbox.dispatched

    sandbox.charge_status = "CANCELED"
    assert (
        await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox, "CANCELED"))
    ).status_code == 200
    async with uow:
        unpaid = await transaction_repository.find_by_external_payment_id(
            str(sandbox.payment), gateway_type=PaymentGatewayType.PLATEGA
        )
        assert unpaid.status is TransactionStatus.CANCELED
    assert not sandbox.dispatched

    stopped = await bot(client, "cancel", key=key)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "CANCELED"
    assert (await bot(client, "cancel", key=key)).status_code == 200
    assert sandbox.cancelled == 1

    sandbox.charge_status = "CONFIRMED"
    for _ in range(2):
        result = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox))
        assert result.status_code == 200, result.text
    assert len(sandbox.dispatched) == 1
    assert sandbox.dispatched[0].target_subscription_id == sandbox.target.id
    async with uow:
        paid = await transaction_repository.find_by_external_payment_id(
            str(sandbox.payment), gateway_type=PaymentGatewayType.PLATEGA
        )
        assert paid.status is TransactionStatus.PAID and paid.id == unpaid.id
    assert (await bot(client, "list")).json()["mandates"] == []

    sandbox.charge_status = "CHARGEBACKED"
    assert (
        await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox, "CHARGEBACKED"))
    ).status_code == 200
    async with uow:
        refunded = await transaction_repository.find_by_external_payment_id(
            str(sandbox.payment), gateway_type=PaymentGatewayType.PLATEGA
        )
        assert refunded.status is TransactionStatus.REFUNDED
    assert len(sandbox.dispatched) == 1 and sandbox.cancelled == 1


async def test_lost_create_reply_never_submits_twice(client, sandbox, monkeypatch):
    async def fail(_self, **_kwargs):
        sandbox.created += 1
        raise ReadTimeout("lost response")

    monkeypatch.setattr(PlategaSubscriptions, "create", fail)
    offered = await bot(client, "offer", target=sandbox.target.id)
    key = offered.json()["id"]
    assert (await bot(client, "accept", key=key)).status_code == 502
    assert (await bot(client, "accept", key=key)).json()["status"] == "UNKNOWN"
    assert (await bot(client, "offer", target=sandbox.target.id)).status_code == 409
    assert sandbox.created == 1


async def test_operator_recovers_only_the_matching_consent(
    client, sandbox, monkeypatch, owner_auth_headers
):
    async def lost(_self, **_kwargs):
        sandbox.created += 1
        raise ReadTimeout("lost response")

    monkeypatch.setattr(PlategaSubscriptions, "create", lost)
    offer = (await bot(client, "offer", target=sandbox.target.id)).json()
    key = offer["id"]
    assert (await bot(client, "accept", key=key)).status_code == 502
    path = f"/api/v1/transactions/platega-autopay/{key}/recover"
    request = {"provider_id": str(sandbox.provider_id)}
    assert (await client.post(path, json=request)).status_code == 401

    description = "Another enrollment"

    async def read(_self, provider_id):
        return SubscriptionReceipt(
            id=provider_id,
            description=description,
            status="Pending",
            amount=Decimal(offer["price"]),
            currencyCode="RUB",
            intervalUnit="Month",
            intervalCount=1,
        )

    monkeypatch.setattr(PlategaSubscriptions, "read", read)
    assert (await client.post(path, headers=owner_auth_headers, json=request)).status_code == 409
    description = f"Renewal 30d / {key}"
    result = await client.post(path, headers=owner_auth_headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "PENDING" and not result.json()["checkout_url"]
    assert sandbox.created == 1


async def test_active_yookassa_blocks_enrollment(client, sandbox, session, uow):
    async with uow:
        session.add(
            RecurringPayment(
                subscription_id=sandbox.target.id,
                enabled=True,
                next_attempt_at=datetime.now(timezone.utc),
            )
        )
    assert (await bot(client, "offer", target=sandbox.target.id)).status_code == 409
    assert sandbox.created == 0


async def test_disabled_gate_hides_recurring_options(client, sandbox, monkeypatch):
    monkeypatch.delenv("PILOT_PLATEGA_AUTOPAY")
    assert (await bot(client, "list")).json() == {"mandates": [], "options": []}
    assert (await bot(client, "offer", target=sandbox.target.id)).status_code == 409
    assert sandbox.created == 0


async def test_platega_offer_records_the_published_shop_terms(
    client,
    sandbox,
    uow,
    legal_repository,
    user_repository,
):
    async with uow:
        user = await user_repository.find_by_telegram_id(OWNER)
        document = LegalDocumentKind.OFFER
        await legal_repository.update_document(document, show_in_bot=True, show_in_cabinet=False)
        await legal_repository.add_revision(
            CreateLegalRevisionDto(
                kind=document,
                locale=user.language,
                channel=None,
                title="Offer",
                body="First",
                created_by=None,
            )
        )
    before = await bot(client, "offer", target=sandbox.target.id)
    assert before.status_code == 200 and "/terms" in before.json()["consent_text"]
    async with uow:
        revision = await legal_repository.add_revision(
            CreateLegalRevisionDto(
                kind=document,
                locale=user.language,
                channel=None,
                title="Offer",
                body="Second",
                created_by=None,
            )
        )
    assert (await bot(client, "accept", key=before.json()["id"])).status_code == 409
    assert sandbox.created == 0
    after = await bot(client, "offer", target=sandbox.target.id)
    result = await bot(client, "accept", key=after.json()["id"])
    assert result.status_code == 200, result.text
    assert sandbox.created == 1
    async with uow:
        acceptances = await legal_repository.list_acceptances(user_id=user.id)
        assert [(a.revision.id, a.trigger) for a in acceptances] == [
            (revision.id, LegalAcceptanceTrigger.PAYMENT)
        ]


@pytest.mark.parametrize("purchase_type", [PurchaseType.NEW, PurchaseType.CHANGE])
async def test_platega_checkout_renews_only_the_subscription_it_fulfills(
    client,
    sandbox,
    uow,
    session,
    plan_repository,
    transaction_repository,
    subscription_repository,
    purchase_type,
):
    async with uow:
        plan = await plan_repository.create(
            CreatePlanDto(
                name="Another plan",
                public_code="another-pilot-plan",
                type=PlanType.BOTH,
                traffic_limit=200,
                device_limit=4,
            )
        )
        await plan_repository.set_durations(
            plan.id, [SetPlanDurationDto(days=30, order_index=0, base_price=Decimal("720"))]
        )
        await plan_repository.update(UpdatePlanDto(plan_id=plan.id, is_active=True))
    target = sandbox.target.id if purchase_type is PurchaseType.CHANGE else None
    fields = {
        "purchase_type": purchase_type.value,
        "target": target,
        "plan_id": plan.id,
        "days": 30,
    }
    invalid = await bot(client, "offer", **{**fields, "days": 0})
    assert invalid.status_code == 409, invalid.text
    offer = await bot(client, "offer", **fields)
    assert offer.status_code == 200, offer.text
    accepted = await bot(client, "accept", key=offer.json()["id"])
    assert accepted.status_code == 200, accepted.text
    async with uow:
        assert await transaction_repository.count_open_new_orders(
            sandbox.target.user_id, datetime_now()
        ) == int(purchase_type is PurchaseType.NEW)

    sandbox.charge_status = "CANCELED"
    canceled = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox, "CANCELED"))
    assert canceled.status_code == 200, canceled.text
    assert not sandbox.dispatched
    sandbox.payment = uuid4()
    sandbox.charge_status = "CONFIRMED"
    sandbox.provider_status = "Active"
    for _ in range(2):
        response = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox))
        assert response.status_code == 200, response.text
    (first,) = sandbox.dispatched
    assert first.purchase_type is purchase_type
    assert first.target_subscription_id == target
    if target is not None:
        assert first.previous_plan_snapshot.plan_id == sandbox.target.plan_snapshot.plan_id

    sandbox.payment = uuid4()
    early = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox))
    assert early.status_code == 503, early.text
    async with uow:
        # Simulate the native worker finishing, including replacement during a plan change.
        if target is not None:
            await subscription_repository.mark_deleted(target)
        destination = await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=first.user_id,
                remnawave_user_id=803,
                status=sandbox.target.status,
                is_trial=False,
                traffic_limit=200,
                device_limit=4,
                expire_at=sandbox.target.expire_at,
                url=sandbox.target.url,
                plan_snapshot=first.plan_snapshot,
            )
        )
        await transaction_repository.mark_fulfilled(first.id, destination.id)
        with pytest.raises(IntegrityError, match="Stop Platega"):
            async with session.begin_nested():
                session.add(
                    RecurringPayment(
                        subscription_id=destination.id, enabled=True, next_attempt_at=datetime_now()
                    )
                )
                await session.flush()

    listed = await bot(client, "list")
    assert listed.json()["mandates"][0]["subscription_id"] == destination.id
    response = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox))
    assert response.status_code == 200, response.text
    renewal = sandbox.dispatched[1]
    assert renewal.purchase_type is PurchaseType.RENEW
    assert renewal.target_subscription_id == destination.id

    async with uow:
        await subscription_repository.mark_deleted(destination.id)
    sandbox.payment = uuid4()
    late = await client.post(HOOK, headers=WEBHOOK_HEADERS, json=charge(sandbox))
    assert late.status_code == 200, late.text
    async with uow:
        held = await transaction_repository.find_by_external_payment_id(
            str(sandbox.payment), gateway_type=PaymentGatewayType.PLATEGA
        )
        assert held.fulfillment_hold is FulfillmentHold.PLAN_CHANGED
    assert sandbox.cancelled == 1 and len(sandbox.dispatched) == 2

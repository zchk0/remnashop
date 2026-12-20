from datetime import timedelta

import pytest
from sqlalchemy import update

from app.core.db.models.transaction import Transaction
from app.core.enums import PaymentGatewayType, PurchaseType, TransactionStatus
from app.core.exceptions import ConflictError, ValidationError
from app.core.utils.time import datetime_now
from app.modules.transactions.dto import CheckTransactionPaymentDto, FulfillTransactionDto
from app.modules.transactions.gateways.base import ProviderPayment
from app.modules.transactions.usecases import FulfillTransactionUseCase
from tests.fakes.dispatch import RecordingDispatch
from tests.fakes.events import RecordingEventPublisher
from tests.fakes.recurring import make_recurring_lifecycle
from tests.modules.subscriptions.factories import create_subscription
from tests.modules.transactions.test_check_payment import _order, _StubGateway, _use_case


async def test_manual_grant_keeps_money_unconfirmed_until_provider_reply(
    session,
    uow,
    transaction_repository,
    idempotency_repository,
    user_repository,
    admin_actor,
    user_id,
    plan_id,
):
    order = await _order(
        transaction_repository,
        uow,
        user_id=user_id,
        plan_id=plan_id,
        gateway_type=PaymentGatewayType.PLATEGA,
    )
    async with uow:
        await transaction_repository.mark_status(order.id, TransactionStatus.CANCELED)
    dispatch = RecordingDispatch()
    events = RecordingEventPublisher()
    issue = FulfillTransactionUseCase(
        transaction_repository,
        idempotency_repository,
        user_repository,
        events,
        uow,
        dispatch,
        make_recurring_lifecycle(session),
    )
    arguments = {"transaction_id": order.id, "client_ip": "127.0.0.1"}
    with pytest.raises(ValidationError):
        await issue(admin_actor, FulfillTransactionDto(**arguments, reason="  "))
    reason = "Confirmed by support"
    payload = FulfillTransactionDto(**arguments, reason=reason)
    result = await issue(admin_actor, payload)
    assert result.order.status is TransactionStatus.CANCELED
    assert result.order.paid_at is None and result.order.fulfillment_approved
    assert events.events[0].reason == reason
    assert dispatch.messages[0]["price_paid"] == "0"
    with pytest.raises(ConflictError):
        await issue(admin_actor, payload)
    assert len(dispatch.messages) == 1

    async with uow:
        await idempotency_repository._assert_order_paid(order.idempotency_key)
        now = datetime_now()
        orders = await transaction_repository.list_paid_awaiting_reconciliation(
            now + timedelta(minutes=1),
            since=now - timedelta(days=1),
        )
        assert [row.id for row in orders] == [order.id]

    check = _use_case(
        _StubGateway(
            ProviderPayment(
                paid=True,
                amount=order.final_price,
                reference=order.idempotency_key,
            )
        ),
        session,
        transaction_repository,
        user_repository,
        uow,
        events,
        dispatch,
    )
    checked = await check(admin_actor, CheckTransactionPaymentDto(**arguments))
    assert checked.transaction.order.status is TransactionStatus.PAID
    assert checked.transaction.order.paid_at is not None
    assert len(dispatch.messages) == 1


async def test_legacy_renewal_needs_explicit_target_of_order_owner(
    session,
    uow,
    transaction_repository,
    idempotency_repository,
    user_repository,
    subscription_repository,
    admin_actor,
    plan_id,
):
    owned = await create_subscription(
        subscription_repository,
        user_repository,
        telegram_id=808001,
        remnawave_user_id=801,
        plan_id=plan_id,
    )
    different = await create_subscription(
        subscription_repository,
        user_repository,
        telegram_id=808002,
        remnawave_user_id=802,
        plan_id=plan_id,
    )
    order = await _order(transaction_repository, uow, user_id=owned.user_id, plan_id=plan_id)
    async with uow:
        await session.execute(
            update(Transaction)
            .where(Transaction.id == order.id)
            .values(purchase_type=PurchaseType.RENEW, status=TransactionStatus.CANCELED)
        )
    dispatch = RecordingDispatch()
    issue = FulfillTransactionUseCase(
        transaction_repository,
        idempotency_repository,
        user_repository,
        RecordingEventPublisher(),
        uow,
        dispatch,
        make_recurring_lifecycle(session),
    )
    payload = {
        "transaction_id": order.id,
        "client_ip": "127.0.0.1",
        "reason": "Original renewal confirmed",
    }
    with pytest.raises(ValidationError, match="Confirm the target"):
        await issue(admin_actor, FulfillTransactionDto(**payload))
    with pytest.raises(ValidationError, match="does not belong"):
        await issue(
            admin_actor, FulfillTransactionDto(**payload, target_subscription_id=different.id)
        )
    assert not dispatch.messages
    saved = await issue(
        admin_actor, FulfillTransactionDto(**payload, target_subscription_id=owned.id)
    )
    assert saved.order.target_subscription_id == owned.id
    assert dispatch.messages[0]["target_subscription_id"] == owned.id

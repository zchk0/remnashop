from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dishka import AsyncContainer
from remnapy.controllers import UsersController
from sqlalchemy import update

from app.core.db.models.bot_settings import BotSettings
from app.core.db.models.transaction import Transaction
from app.core.enums import (
    Currency,
    PaymentGatewayType,
    PromocodeRewardType,
    PurchaseType,
    TransactionStatus,
)
from app.core.exceptions import ConflictError
from app.modules.plans.dto import SetPlanDurationDto
from app.modules.promocodes.dto import CreatePromocodeDto
from app.modules.settings.dto import UpdateShopSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.subscriptions.lifecycle import SubscriptionLifecycleService
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.device_quote_response import device_methods
from app.modules.transactions.dto import (
    CataloguePlanDto,
    CheckTransactionPaymentDto,
    QuoteCheckoutDto,
)
from app.modules.transactions.gateways.platega import PlategaGateway
from app.modules.transactions.gateways.valutix import ValutixGateway
from app.modules.transactions.usecases import QuoteCatalogueUseCase, QuoteCheckoutUseCase
from app.modules.users.dto import UpdateUserDto
from app.modules.users.repository import UserRepository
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


async def _quote(container: AsyncContainer, user_id: int, *plans: CataloguePlanDto):
    async with container() as scope:
        actor = await (await scope.get(UserRepository)).find_by_id(user_id)
        return await (await scope.get(QuoteCatalogueUseCase))(actor, list(plans))


async def test_app_quote_uses_telegram_pricing(
    test_container, user_id, plan, session, gateway_repository, uow
):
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
    result = await _quote(
        test_container,
        user_id,
        CataloguePlanDto(plan_id=plan.id, days=[30], purchase=PurchaseType.NEW),
    )
    assert result.bot_username == "pilot_example_bot"
    (row,) = device_methods(result.plans[plan.id].durations[30])
    assert row.is_recommended and row.currency == Currency.RUB
    (option,) = row.options
    assert Decimal(row.final_amount) == Decimal(option.final_amount) == 600
    assert Decimal(option.plan_amount) == 500
    assert Decimal(option.markup_amount) == 50
    assert Decimal(option.min_amount_raise) == 50


async def test_app_quote_applies_purchase_promocode_per_duration(
    test_container,
    user_id,
    plan,
    plan_repository,
    session,
    gateway_repository,
    promocode_repository,
    user_repository,
    uow,
):
    kind = PaymentGatewayType.YOOKASSA
    async with uow:
        await session.merge(BotSettings(id=1, username="pilot_example_bot"))
        await gateway_repository.update_settings(kind, {"shop_id": "123", "api_key": "test"})
        await gateway_repository.set_active(kind, True)
        await gateway_repository.set_channels(kind, telegram_enabled=True, cabinet_enabled=False)
        await plan_repository.set_durations(
            plan.id,
            [
                SetPlanDurationDto(days=7, order_index=0, base_price=Decimal("500")),
                SetPlanDurationDto(days=30, order_index=1, base_price=Decimal("500")),
            ],
        )
        promo = await promocode_repository.create(
            CreatePromocodeDto(
                code="MIN30DAYS",
                reward_type=PromocodeRewardType.PURCHASE_DISCOUNT,
                reward=20,
                min_purchase_duration_days=30,
            )
        )
        await user_repository.update_fields(
            user_id, UpdateUserDto(purchase_discount=20, purchase_discount_promocode_id=promo.id)
        )

    result = await _quote(
        test_container,
        user_id,
        CataloguePlanDto(plan_id=plan.id, days=[7, 30], purchase=PurchaseType.NEW),
    )

    assert {
        days: Decimal(device_methods(rows)[0].final_amount)
        for days, rows in result.plans[plan.id].durations.items()
    } == {7: 500, 30: 400}


@pytest.mark.parametrize("purchase", list(PurchaseType))
async def test_app_quote_of_many_plans(
    test_container,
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
        if purchase is not PurchaseType.NEW:
            target = await _seed_subscription(
                subscription_repository,
                user_id=user_id,
                remnawave_user_id=81827,
                plan_id=plan.id if purchase is PurchaseType.RENEW else plan.id + 100,
            )
    calls = 0
    original = CheckoutPricer.load_purchasable_plans

    async def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(CheckoutPricer, "load_purchasable_plans", counted)
    asked = CataloguePlanDto(
        plan_id=plan.id, days=[30, 90, 30], purchase=purchase, target_id=target
    )
    missing = replace(asked, plan_id=plan.id + 999999)
    result = await _quote(test_container, user_id, missing, asked)
    assert calls == 1
    assert not result.depends_on_usage
    assert result.plans[missing.plan_id].refusal is not None
    quotes = result.plans[plan.id]
    assert quotes.is_sold
    assert {
        days: Decimal(device_methods(rows)[0].final_amount)
        for days, rows in quotes.durations.items()
    } == {30: 550, 90: 1320}
    if purchase is PurchaseType.RENEW:
        async with uow:
            await _make_unlimited(subscription_repository, target)
        same = await _quote(test_container, user_id, replace(asked, purchase=PurchaseType.CHANGE))
        assert same.plans[plan.id].is_current
        assert not same.plans[plan.id].is_sold
    if purchase is PurchaseType.CHANGE:
        refused = await _quote(test_container, user_id, replace(asked, target_id=target + 1000))
        assert refused.plans[plan.id].refusal is not None


@pytest.mark.parametrize(("used_percent", "unlimited"), [(0, False), (85, False), (85, True)])
async def test_app_quote_of_a_credited_change_is_checkouts(
    test_container,
    user_id,
    plan,
    plan_repository,
    session,
    subscription_repository,
    gateway_repository,
    uow,
    monkeypatch,
    used_percent,
    unlimited,
):
    async with uow:
        await session.merge(BotSettings(id=1, username="pilot_example_bot"))
        await gateway_repository.update_settings(
            PaymentGatewayType.YOOKASSA, {"shop_id": "123", "api_key": "test"}
        )
        for kind in (PaymentGatewayType.YOOKASSA, PaymentGatewayType.TELEGRAM_STARS):
            await gateway_repository.set_active(kind, True)
            await gateway_repository.set_channels(
                kind, telegram_enabled=True, cabinet_enabled=False
            )
        await gateway_repository.set_markup(PaymentGatewayType.YOOKASSA, None, Decimal("10"))
        await plan_repository.set_durations(
            plan.id,
            [
                SetPlanDurationDto(days=days, order_index=index, base_price=Decimal(price))
                for index, (days, price) in enumerate(((30, 300), (90, 700), (0, 5000)))
            ],
        )
        await SettingsRepository(session).update_shop_settings(
            UpdateShopSettingsDto(
                plan_change_credit_enabled=True,
                plan_change_traffic_cap_enabled=True,
                fields_set=frozenset(
                    {"plan_change_credit_enabled", "plan_change_traffic_cap_enabled"}
                ),
            )
        )
        target = await _seed_subscription(
            subscription_repository, user_id=user_id, remnawave_user_id=81828, plan_id=plan.id + 100
        )
        if unlimited:
            await _make_unlimited(subscription_repository, target)

    asked_panel = read_segments = 0
    read = SubscriptionLifecycleService.credit_segments

    async def panel_user(*args, **kwargs):
        nonlocal asked_panel
        asked_panel += 1
        return SimpleNamespace(used_traffic_bytes=used_percent * 1024**3)

    async def segments(*args, **kwargs):
        nonlocal read_segments
        read_segments += 1
        return await read(*args, **kwargs)

    monkeypatch.setattr(UsersController, "get_user_by_id", panel_user)
    monkeypatch.setattr(SubscriptionLifecycleService, "credit_segments", segments)

    result = await _quote(
        test_container,
        user_id,
        CataloguePlanDto(
            plan_id=plan.id, days=[30, 90, 0], purchase=PurchaseType.CHANGE, target_id=target
        ),
    )
    assert (read_segments, asked_panel) == (1, 0 if unlimited else 1)
    assert result.depends_on_usage

    durations = result.plans[plan.id].durations
    assert list(durations) == [30, 90, 0]
    async with test_container() as scope:
        actor = await (await scope.get(UserRepository)).find_by_id(user_id)
        checkout = await scope.get(QuoteCheckoutUseCase)
        for days, rows in durations.items():
            assert {row.method.currency for row in rows} == {Currency.RUB, Currency.XTR}
            for row in rows:
                assert row.price == await checkout(
                    actor,
                    QuoteCheckoutDto(
                        plan_id=plan.id,
                        duration_days=days,
                        currency=row.method.currency,
                        gateway_type=row.method.gateway_type,
                        payment_method=row.method.method,
                        change_subscription_id=target,
                    ),
                )
    (month,) = {row.price.change_credit_days for row in durations[30]}
    (forever,) = {
        row.price.change_credit for row in durations[0] if row.method.currency is Currency.RUB
    }
    # 500 left at 10 a day, 15% of it once 85% of the traffic is gone
    assert (month, forever) == ((0, 500) if unlimited else (7 if used_percent else 49, 0))

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fakeredis.aioredis import FakeRedis
from remnapy.enums import TrafficLimitStrategy

from src.application.dto import (
    PlanDto,
    PlanDurationDto,
    PlanPriceDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    SettingsDto,
    SubscriptionDto,
    TelegramUserDto,
)
from src.application.services.pricing import PricingService
from src.application.services.terms import term_end
from src.application.services.trial_captcha import (
    SURGE_KEY,
    CaptchaResult,
    TrialCaptcha,
    TrialChallenge,
)
from src.application.use_cases.gateways.commands.payment import (
    CreatePayment,
    CreatePaymentDto,
    ProcessPayment,
    ProcessPaymentDto,
    SubscriptionLimitError,
)
from src.application.use_cases.subscription.commands.purchase import (
    PurchaseSubscription,
    PurchaseSubscriptionDto,
)
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.constants import USER_KEY
from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus
from src.core.utils.converters import days_to_datetime
from src.core.utils.time import datetime_now
from src.infrastructure.di.providers.retort import RetortProvider
from src.telegram.routers.extra.section_links import _purchase_section
from src.telegram.routers.menu.handlers import on_get_trial
from src.telegram.routers.menu.trial_captcha_image import render
from src.telegram.routers.subscription.getters import confirm_getter, connections_getter
from src.telegram.routers.subscription.handlers import on_duration_select
from src.telegram.states import MainMenu, Subscription


def user():
    return TelegramUserDto(id=5, telegram_id=66, name="Alex")


def plan(amount=0, days=0, trial=False):
    return PlanDto(
        id=7,
        is_active=True,
        is_trial=trial,
        name="Basic",
        durations=[
            PlanDurationDto(
                days=days, prices=[PlanPriceDto(currency=Currency.XTR, price=Decimal(amount))]
            )
        ],
    )


def manager():
    return SimpleNamespace(
        middleware_data={USER_KEY: user()},
        dialog_data={},
        start_data={},
        start=AsyncMock(),
        switch_to=AsyncMock(),
    )


def sub(idx, extra=False):
    return SubscriptionDto(
        id=idx,
        user_id=5,
        user_remna_id=uuid4(),
        traffic_limit=100,
        device_limit=1,
        traffic_limit_strategy=TrafficLimitStrategy.NO_RESET,
        expire_at=datetime_now() + timedelta(days=1),
        url=f"https://example.org/{idx}",
        plan_snapshot=replace(
            PlanSnapshotDto.from_plan(plan(), 30),
            additional=extra,
            panel_key="key" if extra else None,
        ),
    )


@pytest.mark.asyncio
async def test_captcha_surge_retry_stale_user_and_cooldown():
    redis = FakeRedis(decode_responses=True)
    captcha = TrialCaptcha(redis)
    assert not await captcha.required(5, "off")
    assert await captcha.required(5, "always")
    assert not await captcha.required(5, "surge")
    await redis.set(SURGE_KEY, 1)
    assert await captcha.required(5, "surge")
    first = await captcha.challenge(5)
    assert first == await captcha.challenge(5)
    assert len(set(first.options)) == 8
    assert await captcha.answer(6, first.nonce, first.answer) == CaptchaResult.STALE
    wrong = next(x for x in first.options if x != first.answer)
    assert await captcha.answer(5, first.nonce, wrong) == CaptchaResult.WRONG
    second = await captcha.challenge(5)
    assert await captcha.answer(5, first.nonce, wrong) == CaptchaResult.STALE
    assert await captcha.attempts_left(5) == 1
    assert await captcha.answer(5, second.nonce, second.answer) == CaptchaResult.PASSED
    assert await captcha.answer(5, second.nonce, second.answer) == CaptchaResult.STALE
    assert not await captcha.required(5, "always")
    for result in (CaptchaResult.WRONG, CaptchaResult.COOLDOWN):
        ch = await captcha.challenge(6)
        assert (
            await captcha.answer(6, ch.nonce, next(x for x in ch.options if x != ch.answer))
            == result
        )
    assert await captcha.challenge(6) is None
    await redis.aclose()


def test_render_captcha():
    assert render(TrialChallenge.new()).startswith(bytes.fromhex("ffd8"))


@pytest.mark.asyncio
@pytest.mark.parametrize("price,required", [(0, True), (0, False), (99, True)])
async def test_only_free_telegram_trial_uses_captcha(price, required):
    m = manager()
    trial = plan(price, trial=True)
    captcha = AsyncMock()
    captcha.required.return_value = required
    activate = AsyncMock()
    await on_get_trial.__dishka_orig_func__(
        Mock(),
        Mock(),
        m,
        AsyncMock(),
        AsyncMock(),
        RetortProvider().get_retort(),
        AsyncMock(system=AsyncMock(return_value=trial)),
        AsyncMock(),
        activate,
        captcha,
        AsyncMock(get=AsyncMock(return_value=SettingsDto())),
    )
    if price:
        captcha.required.assert_not_awaited()
        assert m.start.await_args.kwargs["data"]["trial_duration"] == 0
        activate.system.assert_not_awaited()
    elif required:
        m.switch_to.assert_awaited_once_with(MainMenu.CAPTCHA)
        activate.system.assert_not_awaited()
    else:
        assert activate.system.await_args.args[0].plan.duration == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [0, 30])
async def test_zero_checkout_without_gateways(days):
    m = manager()
    p = plan(days=days)
    retort = RetortProvider().get_retort()
    m.dialog_data.update(PlanDto=retort.dump(p), purchase_type=PurchaseType.NEW)
    gateways = AsyncMock(get_active=AsyncMock(return_value=[]))
    provider = AsyncMock()
    settings = AsyncMock(get=AsyncMock(return_value=SettingsDto()))
    transactions = AsyncMock(get_recent_pending=AsyncMock(return_value=None))
    create = CreatePayment(
        AsyncMock(), gateways, transactions, provider, Mock(), settings, PricingService()
    )
    await on_duration_select.__dishka_orig_func__(
        Mock(),
        Mock(),
        m,
        days,
        retort,
        AsyncMock(get_by_id=AsyncMock(return_value=p)),
        settings,
        gateways,
        AsyncMock(),
        PricingService(),
        create._execute,
    )
    m.switch_to.assert_awaited_once_with(state=Subscription.CONFIRM)
    result = await confirm_getter.__dishka_orig_func__(
        m, user(), retort, Mock(), gateways, PricingService()
    )
    assert result["is_free"] and not result["url"]
    tx = transactions.create.await_args.args[0]
    assert tx.plan_snapshot.duration == days and not tx.plan_snapshot.is_trial
    provider.system.assert_not_awaited()
    gateways.get_by_type.assert_not_awaited()
    assert sub(1).is_unlimited is False
    assert replace(sub(1), expire_at=days_to_datetime(0)).is_unlimited


@pytest.mark.asyncio
async def test_additional_order_limit_and_reserved_key():
    settings = SettingsDto()
    settings.extra.max_subscriptions = 2
    tx = AsyncMock(get_recent_pending=AsyncMock(return_value=None))
    create = CreatePayment(
        AsyncMock(),
        Mock(),
        tx,
        Mock(),
        Mock(),
        AsyncMock(get_fresh=AsyncMock(return_value=settings)),
        PricingService(),
    )
    data = CreatePaymentDto(
        replace(PlanSnapshotDto.from_plan(plan(), 0), additional=True),
        PricingService().calculate(user(), Decimal(0), Currency.XTR),
        PurchaseType.NEW,
        PaymentGatewayType.TELEGRAM_STARS,
        free_currency=Currency.XTR,
    )
    tx.check_additional_capacity.return_value = False
    with pytest.raises(SubscriptionLimitError):
        await create._execute(user(), data)
    tx.check_additional_capacity.assert_awaited_once_with(5, 2)
    tx.create.assert_not_awaited()
    tx.check_additional_capacity.return_value = True
    await create._execute(user(), data)
    assert tx.create.await_args.args[0].plan_snapshot.panel_key


@pytest.mark.asyncio
@pytest.mark.parametrize("amount,owner", [(0, 77), (99, 5)])
async def test_free_callback_rejects_foreign_or_paid_order(amount, owner):
    service = ProcessPayment.__new__(ProcessPayment)
    service.uow = AsyncMock()
    tx = SimpleNamespace(
        user_id=owner, pricing=PricingService().calculate(user(), Decimal(amount), Currency.XTR)
    )
    service.transaction_dao = AsyncMock(get_by_payment_id=AsyncMock(return_value=tx))
    dto = ProcessPaymentDto(
        payment_id=uuid4(),
        gateway_type=PaymentGatewayType.TELEGRAM_STARS,
        new_transaction_status=TransactionStatus.COMPLETED,
        free_user_id=5,
    )
    assert not await service._execute(user(), dto)
    service.transaction_dao.transition_status.assert_not_awaited()


@pytest.mark.asyncio
async def test_off_sale_renewal_is_explicit_and_never_trial():
    p = plan()
    p.is_active = False
    catalog = GetAvailablePlans(
        AsyncMock(),
        AsyncMock(get_by_id=AsyncMock(return_value=p), get_active_plans=AsyncMock(return_value=[])),
    )
    assert not await catalog.renewal(p.id)
    p.renewal_enabled = True
    assert await catalog.renewal(p.id) == p
    assert await catalog.system(user()) == []
    p.is_trial = True
    assert not await catalog.renewal(p.id)


@pytest.mark.asyncio
async def test_renew_only_selected_additional_subscription():
    main, extra = sub(1), sub(2, True)
    dao = AsyncMock(
        get_current=AsyncMock(return_value=main), get_additional=AsyncMock(return_value=[extra])
    )
    links = await connections_getter.__dishka_orig_func__(
        manager(), user(), Mock(get=str), dao, AsyncMock()
    )
    assert [link["url"] for link in links["links"]] == [main.url, extra.url]
    assert [item["id"] for item in links["renewals"]] == [2]
    panel = AsyncMock()
    purchase = PurchaseSubscription(AsyncMock(), AsyncMock(), dao, panel)
    before = extra.expire_at
    dao.lock_owned.side_effect = [main, None, extra]
    tx = SimpleNamespace(
        purchase_type=PurchaseType.RENEW,
        plan_snapshot=replace(extra.plan_snapshot, renewal_id=extra.id),
        pricing=SimpleNamespace(is_free=False),
    )
    for other in (main, replace(extra, user_id=999)):
        with pytest.raises(ValueError):
            await purchase._execute(user(), PurchaseSubscriptionDto(user(), tx, other))
    panel.update_user_subscription.assert_not_awaited()
    await purchase._execute(user(), PurchaseSubscriptionDto(user(), tx, extra))
    assert extra.expire_at == term_end(before, 30)[0]
    assert panel.update_user_subscription.await_args.kwargs["uuid"] == extra.user_remna_id
    dao.update.assert_awaited_once_with(extra)


@pytest.mark.asyncio
async def test_buy_offer_and_off_sale_deeplink_only_for_owner():
    owner = sub(1)
    subscriptions = AsyncMock(get_current=AsyncMock(return_value=owner))
    catalog = AsyncMock(system=AsyncMock(return_value=[]), renewal=AsyncMock(return_value=plan()))
    gateways = AsyncMock(get_active=AsyncMock(return_value=[]))
    match = AsyncMock(system=AsyncMock(return_value=None))
    args = (subscriptions, gateways, catalog, match)
    assert await _purchase_section(user(), "buy", *args) == (Subscription.ADDITIONAL, None)
    assert await _purchase_section(user(), "renew", *args) == (Subscription.PLAN, {"plan_id": 7})
    catalog.renewal.assert_awaited_once_with(owner.plan_snapshot.id)
    subscriptions.get_current.return_value = None
    assert await _purchase_section(user(), "renew", *args) == (Subscription.MAIN, None)


@pytest.mark.asyncio
async def test_additional_purchase_keeps_existing_panel_profile():
    main = sub(1)
    snapshot = replace(main.plan_snapshot, additional=True, panel_key="reserved")
    tx = SimpleNamespace(
        purchase_type=PurchaseType.NEW, plan_snapshot=snapshot, pricing=PriceDetailsDto.test()
    )
    remote = SimpleNamespace(
        uuid=uuid4(),
        id=123,
        status="ACTIVE",
        expire_at=main.expire_at,
        subscription_url="https://example.org/extra",
    )
    panel = AsyncMock(create_user=AsyncMock(return_value=remote))
    dao = AsyncMock()
    purchase = PurchaseSubscription(AsyncMock(), AsyncMock(), dao, panel)
    dao.lock_owned.return_value = main
    actor = user()
    await purchase._execute(actor, PurchaseSubscriptionDto(actor, tx, main))
    panel.create_user.assert_awaited_once_with(actor, plan=snapshot, short_uuid="reserved")
    panel.update_user_subscription.assert_not_awaited()
    assert dao.create.await_args.kwargs["subscription"].url == remote.subscription_url
    assert main.url == "https://example.org/1"

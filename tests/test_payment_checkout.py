import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from src.application.dto import (
    PaymentGatewayDto,
    PaymentResultDto,
    PlanDto,
    PlanDurationDto,
    PlanPriceDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    SettingsDto,
    TelegramUserDto,
    UserDto,
)
from src.application.dto.payment_gateway import (
    ValutixGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
)
from src.application.dto.settings import ExtraSettingsDto, RecommendedPaymentDto
from src.application.services import PricingService
from src.application.services.checkout import checkout_options
from src.application.use_cases.gateways.commands.checkout_settings import parse_gateway_markups
from src.application.use_cases.gateways.commands.payment import (
    CreateDefaultPaymentGateway,
    CreatePayment,
    CreatePaymentDto,
    CreateTestPayment,
)
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.constants import USER_KEY
from src.core.enums import Currency, PaymentGatewayType, PurchaseType, Role
from src.core.exceptions import GatewayNotConfiguredError
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.payment_gateways.valutix import ValutixGateway
from src.infrastructure.payment_gateways.yookassa import YookassaGateway
from src.telegram.routers.subscription.getters import payment_method_getter
from src.telegram.routers.subscription.handlers import _create_payment_and_get_data
from src.telegram.routers.subscription.yookassa_autopay import on_yookassa_autopay_consent
from src.telegram.states import Subscription
from src.web.endpoints.payments import _process_payment_webhook
from src.web.endpoints.public.subscription import (
    _create_web_payment,
    _gateway_price,
    _validate_gateway_for_web,
    purchase_subscription,
)
from src.web.schemas.subscription import PurchaseRequest


async def test_web_quote_matches_invoice_and_saved_price():
    kind = PaymentGatewayType.YOOKASSA
    gateway = YookassaGateway.__new__(YookassaGateway)
    gateway.settings = YooKassaGatewaySettingsDto(
        shop_id="bot", web_shop_id="web", web_api_key=SecretStr("key"), method_order="sbp,bank_card"
    )
    gateway.data = PaymentGatewayDto(type=kind, currency=Currency.RUB, settings=gateway.settings)
    gateway.handle_create_payment = AsyncMock(
        return_value=PaymentResultDto(id=uuid4(), url="https://example.test")
    )
    settings = SettingsDto(
        extra=ExtraSettingsDto(
            payment_markups_enabled=True,
            payment_markups={kind: {"": Decimal(5), "bank_card": Decimal("12.50")}},
            recommended_payment=RecommendedPaymentDto(gateway_type=kind, method_id="bank_card"),
        )
    )
    retort = RetortProvider().get_retort()
    settings = retort.load(retort.dump(settings), SettingsDto)
    i18n = SimpleNamespace(get=lambda key, **kwargs: key)
    service = PricingService()
    user = UserDto(id=1, name="Buyer", personal_discount=20)
    duration = PlanDurationDto(
        days=30, prices=[PlanPriceDto(currency=Currency.RUB, price=Decimal(100))]
    )
    offer = _gateway_price(
        gateway.data, duration, user, i18n, settings.extra, service, apply_discount=True
    )
    assert offer.is_recommended
    assert offer.final_amount == "80"
    assert offer.default_checkout_price.final_amount == "84"
    card, sbp = offer.payment_methods
    assert card.id == "bank_card" and card.is_recommended
    assert card.checkout_price.final_amount == "90"
    assert sbp.id == "sbp" and not sbp.is_recommended
    assert sbp.checkout_price.final_amount == "80"

    orders = SimpleNamespace(create=AsyncMock(), get_recent_pending=AsyncMock(return_value=None))
    create = CreatePayment(
        AsyncMock(),
        Mock(),
        orders,
        SimpleNamespace(system=AsyncMock(return_value=gateway)),
        SimpleNamespace(get_translator_by_locale=Mock(return_value=i18n)),
        SimpleNamespace(get_fresh=AsyncMock(return_value=settings)),
        service,
    )
    data = CreatePaymentDto(
        plan_snapshot=replace(PlanSnapshotDto.test(), duration=30),
        pricing=service.calculate_for_duration(user, duration, Currency.RUB),
        purchase_type=PurchaseType.NEW,
        gateway_type=kind,
        payment_method=card.id,
        channel="web",
    )
    for amount in (None, Decimal(80)):
        with pytest.raises(HTTPException) as error:
            await _create_web_payment(create, user, replace(data, expected_final_amount=amount))
        assert error.value.status_code == 409
        assert error.value.detail["code"] == "CHECKOUT_PRICE_CHANGED"
    gateway.handle_create_payment.assert_not_awaited()
    orders.create.assert_not_awaited()

    result = await _create_web_payment(
        create, user, replace(data, expected_final_amount=Decimal(card.checkout_price.final_amount))
    )
    order = orders.create.await_args.args[0]
    assert order.gateway_account == "web" and order.payment_method == "bank_card"
    assert order.pricing == result.pricing
    assert gateway.handle_create_payment.await_args.kwargs["amount"] == order.pricing.final_amount
    settings.extra.payment_markups_enabled = False
    stored = retort.load(retort.dump(order.pricing), PriceDetailsDto)
    assert stored.final_amount == Decimal(90)
    assert stored.amount_for_plan == Decimal(80)
    assert stored.method_markup_amount == Decimal(10)

    await _create_web_payment(create, user, data)
    assert orders.create.await_args.args[0].pricing.final_amount == Decimal(80)

    settings.extra.payment_markups_enabled = True
    gateway.handle_create_payment.reset_mock()
    free_price = service.calculate(replace(user, personal_discount=100), Decimal(100), Currency.RUB)
    await _create_web_payment(create, user, replace(data, pricing=free_price))
    assert orders.create.await_args.args[0].pricing.is_free
    gateway.handle_create_payment.assert_not_awaited()


@pytest.mark.parametrize("price_changed", [False, True])
async def test_card_consent_matches_yookassa_checkout_and_renewal(price_changed, monkeypatch):
    kind = PaymentGatewayType.YOOKASSA
    gateway_data = PaymentGatewayDto(
        type=kind,
        currency=Currency.RUB,
        is_active=True,
        settings=YooKassaGatewaySettingsDto(
            shop_id="bot-store", method_order="sbp", autopay_enabled=True
        ),
    )
    initial_id, renewal_id = uuid4(), uuid4()
    requests = []

    def accept_payment(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v3/payments"
        payload = json.loads(request.content)
        requests.append(payload)
        if "payment_method_id" in payload:
            return httpx.Response(
                200, json={"id": str(renewal_id), "metadata": payload["metadata"]}
            )
        return httpx.Response(
            200,
            json={
                "id": str(initial_id),
                "confirmation": {"confirmation_url": "https://payment.example.test/"},
            },
        )

    async with httpx.AsyncClient(
        base_url=YookassaGateway.API_BASE, transport=httpx.MockTransport(accept_payment)
    ) as client:
        monkeypatch.setattr(YookassaGateway, "_make_client", lambda *args, **kwargs: client)
        gateway = YookassaGateway(
            gateway_data,
            SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username="test_bot"))),
            Mock(),
        )
        shown = SettingsDto(
            extra=ExtraSettingsDto(
                payment_markups_enabled=True,
                payment_markups={
                    kind: {"": Decimal(5), "sbp": Decimal(10), "bank_card": Decimal(25)}
                },
            )
        )
        repriced = replace(
            shown, extra=replace(shown.extra, payment_markups={kind: {"bank_card": Decimal(50)}})
        )
        settings_dao = SimpleNamespace(
            get_fresh=AsyncMock(side_effect=[shown, shown, repriced if price_changed else shown])
        )
        gateway_dao = SimpleNamespace(
            get_active=AsyncMock(return_value=[gateway_data]),
            get_by_type=AsyncMock(return_value=gateway_data),
        )
        transactions = SimpleNamespace(create=AsyncMock())
        translator = SimpleNamespace(get=lambda key, **kwargs: key)
        hub = SimpleNamespace(get_translator_by_locale=Mock(return_value=translator))
        pricing = PricingService()
        create_payment = CreatePayment(
            AsyncMock(),
            gateway_dao,
            transactions,
            SimpleNamespace(system=AsyncMock(return_value=gateway)),
            hub,
            settings_dao,
            pricing,
        )
        user = TelegramUserDto(id=4, name="Buyer", telegram_id=55, personal_discount=20)
        plan = PlanDto(
            id=8,
            name="Plan",
            durations=[
                PlanDurationDto(
                    days=30, prices=[PlanPriceDto(currency=Currency.RUB, price=Decimal(100))]
                )
            ],
        )
        retort = RetortProvider().get_retort()
        dialog = SimpleNamespace(
            middleware_data={USER_KEY: user},
            dialog_data={
                PlanDto.__name__: retort.dump(plan),
                "selected_duration": 30,
                "purchase_type": PurchaseType.NEW,
            },
            switch_to=AsyncMock(),
        )
        preview = await payment_method_getter.__dishka_orig_func__(
            dialog_manager=dialog,
            user=user,
            retort=retort,
            i18n=translator,
            plan_dao=Mock(),
            subscription_dao=Mock(),
            payment_gateway_dao=gateway_dao,
            settings_dao=settings_dao,
            match_plan=Mock(),
            pricing_service=pricing,
        )
        assert Decimal(preview["yookassa_autopay"]["price"]) == Decimal(100)
        assert preview["yookassa_autopay"]["markup"] == Decimal(20)

        async def enroll(user_id, checkout):
            assert user_id == user.id
            return await checkout()

        notifier = SimpleNamespace(notify_user=AsyncMock())
        await on_yookassa_autopay_consent.__dishka_orig_func__(
            SimpleNamespace(answer=AsyncMock()),
            Mock(),
            dialog,
            retort,
            gateway_dao,
            settings_dao,
            pricing,
            create_payment,
            SimpleNamespace(enroll=enroll),
            notifier,
        )
        if price_changed:
            assert not requests
            transactions.create.assert_not_awaited()
            notifier.notify_user.assert_awaited_once_with(
                user, i18n_key="ntf-subscription.checkout-price-changed"
            )
            dialog.switch_to.assert_awaited_once_with(Subscription.PAYMENT_METHOD)
            return

        dialog.switch_to.assert_awaited_once_with(Subscription.CONFIRM)
        order = transactions.create.await_args.args[0]
        assert order.payment_id == initial_id
        assert order.payment_method == "bank_card"
        assert order.gateway_account == "bot-store"
        assert order.plan_snapshot.duration == 30
        assert order.pricing.final_amount == Decimal(100)
        assert requests[0]["payment_method_data"] == {"type": "bank_card"}
        assert requests[0]["save_payment_method"] is True
        shown.extra.payment_markups = repriced.extra.payment_markups
        assert await gateway.charge_saved_method(order, uuid4(), "saved-card") == renewal_id
        assert requests[1]["payment_method_id"] == "saved-card"
        expected_amount = {"value": str(order.pricing.final_amount), "currency": "RUB"}
        assert requests[0]["amount"] == requests[1]["amount"] == expected_amount


@pytest.mark.parametrize("source", ["telegram", "web", "test"])
async def test_valutix_order_uses_the_local_customer_id(source, monkeypatch):
    kind = PaymentGatewayType.VALUTIX
    gateway_data = PaymentGatewayDto(
        type=kind,
        currency=Currency.RUB,
        is_active=True,
        settings=ValutixGatewaySettingsDto(api_key=SecretStr("test-merchant-key")),
    )
    payment_id = uuid4()
    amount = Decimal(2) if source == "test" else Decimal(120)

    def create_order(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/orders"
        payload = json.loads(request.content)
        assert payload["externalUserId"] == "42"
        assert UUID(payload["externalId"]) != payment_id
        assert Decimal(payload["amount"]) == amount
        return httpx.Response(
            200, json={"id": str(payment_id), "paymentLink": "https://pay.example.test/"}
        )

    async with httpx.AsyncClient(
        base_url=ValutixGateway.API_BASE, transport=httpx.MockTransport(create_order)
    ) as client:
        monkeypatch.setattr(ValutixGateway, "_make_client", lambda *args, **kwargs: client)
        gateway = ValutixGateway(
            gateway_data,
            SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username="test_bot"))),
            SimpleNamespace(get_webhook=lambda _: "https://shop.example.test/valutix"),
        )
        user = UserDto(
            id=42,
            name="Buyer",
            telegram_id=None if source == "web" else 1234,
            is_email_verified=True,
            role=Role.OWNER if source == "test" else Role.USER,
        )
        gateways = SimpleNamespace(get_by_type=AsyncMock(return_value=gateway_data))
        instances = SimpleNamespace(system=AsyncMock(return_value=gateway))
        translator = SimpleNamespace(get=lambda key, **kwargs: key)
        translators = SimpleNamespace(get_translator_by_locale=Mock(return_value=translator))
        orders = SimpleNamespace(create=AsyncMock())
        pricing = PricingService()
        create = CreatePayment(
            AsyncMock(),
            gateways,
            orders,
            instances,
            translators,
            SimpleNamespace(get_fresh=AsyncMock(return_value=SettingsDto())),
            pricing,
        )
        plan = PlanDto(
            id=7,
            public_code="test-plan",
            name="Test plan",
            durations=[
                PlanDurationDto(days=30, prices=[PlanPriceDto(currency=Currency.RUB, price=amount)])
            ],
        )
        if source == "test":
            test_checkout = CreateTestPayment(AsyncMock(), gateways, orders, instances, translators)
            assert (await test_checkout(user, kind)).id == payment_id
        elif source == "web":
            result = await purchase_subscription.__dishka_orig_func__(
                body=PurchaseRequest(plan_code="test-plan", duration_days=30, gateway_type=kind),
                user=user,
                subscription_dao=SimpleNamespace(get_current=AsyncMock(return_value=None)),
                payment_gateway_dao=gateways,
                pricing_service=pricing,
                get_available_plans=SimpleNamespace(system=AsyncMock(return_value=[plan])),
                create_payment=create,
                process_payment=AsyncMock(),
            )
            assert result.payment_id == str(payment_id)
        else:
            dialog = SimpleNamespace(
                middleware_data={USER_KEY: user}, dialog_data={"purchase_type": PurchaseType.NEW}
            )
            result = await _create_payment_and_get_data(
                dialog_manager=dialog,
                plan=plan,
                duration_days=30,
                gateway_type=kind,
                retort=RetortProvider().get_retort(),
                payment_gateway_dao=gateways,
                notifier=Mock(),
                pricing_service=pricing,
                create_payment=create,
            )
            assert result["payment_id"] == str(payment_id)

    orders.create.assert_awaited_once()
    order = orders.create.await_args.args[0]
    assert (order.payment_id, order.user_id, order.is_test) == (payment_id, 42, source == "test")


@pytest.mark.parametrize("currency, expected", [(Currency.XTR, "16"), (Currency.USD, "16.05")])
def test_legacy_price_loads_and_markup_uses_currency_rounding(currency, expected):
    retort = RetortProvider().get_retort()
    base = retort.load(
        {"original_amount": "20", "final_amount": "15", "discount_percent": 25}, PriceDetailsDto
    )
    assert base.amount_for_plan == Decimal(15)
    assert base.method_markup_amount == 0
    pricing = PricingService().apply_payment_markup(base, currency, Decimal(7))
    assert pricing.final_amount == Decimal(expected)
    assert pricing.amount_for_plan == Decimal(15)


@pytest.mark.parametrize("text", ["501", "-1", "12.345", "NaN", "sbp=5\nsbp=10"])
def test_invalid_gateway_markups(text):
    with pytest.raises(ValueError):
        parse_gateway_markups(PaymentGatewayType.YOOKASSA, text)


def test_parse_gateway_markups_accepts_decimal_comma_and_zero_to_clear():
    assert parse_gateway_markups(PaymentGatewayType.YOOKASSA, "default=5,25\nsbp=0") == {
        "": Decimal("5.25")
    }
    assert parse_gateway_markups(PaymentGatewayType.PLATEGA, "0") == {}


async def test_retired_gateway_is_hidden_even_with_old_active_settings():
    kind = PaymentGatewayType.FLIPPAY
    stale = PaymentGatewayDto(type=kind, currency=Currency.RUB, is_active=True)
    assert not stale.available_in("telegram")
    assert not stale.available_in("web")
    assert (
        checkout_options(stale, PriceDetailsDto.test(), ExtraSettingsDto(), PricingService()) == []
    )

    dao = SimpleNamespace(get_by_type=AsyncMock(return_value=stale))
    factory = Mock()
    get_gateway = GetPaymentGatewayInstance(AsyncMock(), dao, factory)
    with pytest.raises(GatewayNotConfiguredError):
        await get_gateway.system(kind)
    with pytest.raises(HTTPException) as error:
        await _validate_gateway_for_web(kind, dao)
    assert error.value.status_code == 404

    response = await _process_payment_webhook(
        kind.value.lower(), Mock(), Mock(), Mock(), get_gateway, Mock(), Mock(), Mock()
    )
    assert response.status_code == 404
    dao.get_by_type.assert_not_awaited()
    factory.assert_not_called()


async def test_gateway_bootstrap_skips_retired_provider():
    dao = SimpleNamespace(get_by_type=AsyncMock(return_value=None), create=AsyncMock())
    await CreateDefaultPaymentGateway(AsyncMock(), dao).system()
    assert [call.args[0].type for call in dao.create.await_args_list] == [
        kind for kind in PaymentGatewayType if kind != PaymentGatewayType.FLIPPAY
    ]

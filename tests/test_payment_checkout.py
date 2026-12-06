from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from src.application.dto import (
    PaymentGatewayDto,
    PaymentResultDto,
    PlanDurationDto,
    PlanPriceDto,
    PlanSnapshotDto,
    PriceDetailsDto,
    SettingsDto,
    UserDto,
)
from src.application.dto.payment_gateway import YooKassaGatewaySettingsDto
from src.application.dto.settings import ExtraSettingsDto, RecommendedPaymentDto
from src.application.services import PricingService
from src.application.services.checkout import checkout_options
from src.application.use_cases.gateways.commands.checkout_settings import parse_gateway_markups
from src.application.use_cases.gateways.commands.payment import (
    CreateDefaultPaymentGateway,
    CreatePayment,
    CreatePaymentDto,
)
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.enums import Currency, PaymentGatewayType, PurchaseType
from src.core.exceptions import GatewayNotConfiguredError
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.payment_gateways.yookassa import YookassaGateway
from src.web.endpoints.payments import _process_payment_webhook
from src.web.endpoints.public.subscription import (
    _create_web_payment,
    _gateway_price,
    _validate_gateway_for_web,
)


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

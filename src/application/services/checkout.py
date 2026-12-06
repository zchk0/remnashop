from dataclasses import dataclass

from src.application.dto import PaymentGatewayDto, PriceDetailsDto
from src.application.dto.payment_gateway import (
    RivaraGatewaySettingsDto,
    YooKassaGatewaySettingsDto,
)
from src.application.dto.settings import ExtraSettingsDto, RecommendedPaymentDto

from .pricing import PricingService


@dataclass(frozen=True)
class CheckoutMethod:
    id: str | None = None
    title: str | None = None
    callback_id: str | None = None


def checkout_methods(gateway: PaymentGatewayDto) -> list[CheckoutMethod]:
    if gateway.type.is_retired:
        return []
    settings = gateway.settings
    if isinstance(settings, RivaraGatewaySettingsDto):
        return [
            CheckoutMethod(method.id, method.title, method.callback_id)
            for method in settings.enabled_methods
        ]
    methods = [CheckoutMethod()]
    if isinstance(settings, YooKassaGatewaySettingsDto):
        methods.extend(
            CheckoutMethod(method, callback_id=method) for method in settings.enabled_methods
        )
    return methods


@dataclass(frozen=True)
class CheckoutOption:
    method: CheckoutMethod
    pricing: PriceDetailsDto
    recommended: bool


def checkout_options(
    gateway: PaymentGatewayDto,
    pricing: PriceDetailsDto,
    settings: ExtraSettingsDto,
    pricing_service: PricingService,
) -> list[CheckoutOption]:
    options = []
    for method in checkout_methods(gateway):
        quote = pricing_service.apply_payment_markup(
            pricing, gateway.currency, settings.payment_markup_for(gateway.type, method.id)
        )
        recommended = settings.recommended_payment == RecommendedPaymentDto(
            gateway_type=gateway.type, method_id=method.id
        )
        options.append(CheckoutOption(method, quote, recommended))
    return sorted(options, key=lambda option: not option.recommended)

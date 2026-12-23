from decimal import Decimal
from typing import Final, Optional

from pydantic import Field

from app.core.dto import ResponseModel
from app.core.enums import Currency, PaymentGatewayType, PaymentMethodKind
from app.modules.transactions.dto import MethodQuoteDto

# the released apps know these two by YooKassa's names
_APP_METHODS: Final[dict[PaymentMethodKind, str]] = {
    PaymentMethodKind.SBERPAY: "sberbank",
    PaymentMethodKind.TPAY: "tinkoff_bank",
}


# outside api/: tobevpn returns them too, and transactions.api would pull in the routers
class DeviceMethodOptionResponse(ResponseModel):
    payment_method: Optional[str]
    title: str
    is_recommended: bool
    plan_amount: Decimal
    markup_percent: Decimal
    markup_amount: Decimal
    min_amount_raise: Decimal
    final_amount: Decimal


class DeviceMethodResponse(ResponseModel):
    gateway_type: PaymentGatewayType
    currency: Currency
    original_amount: Decimal
    discount_percent: int
    plan_discount_percent: int
    credit_days: int
    change_credit: Decimal
    is_recommended: bool = False
    options: list[DeviceMethodOptionResponse] = Field(default_factory=list)
    final_amount: Decimal


def device_methods(quotes: list[MethodQuoteDto]) -> list[DeviceMethodResponse]:
    """One row per gateway, its payment methods as options."""
    rows: dict[PaymentGatewayType, DeviceMethodResponse] = {}
    for item in quotes:
        method, price = item.method, item.price
        row = rows.setdefault(
            method.gateway_type,
            DeviceMethodResponse(
                gateway_type=method.gateway_type,
                currency=method.currency,
                original_amount=price.base_price,
                discount_percent=price.discount_percent,
                plan_discount_percent=price.plan_discount_percent,
                credit_days=price.change_credit_days,
                change_credit=price.change_credit,
                final_amount=price.final_price,
            ),
        )
        if method.method is None:
            row.final_amount = price.final_price
        row.is_recommended |= method.is_recommended
        row.options.append(
            DeviceMethodOptionResponse(
                payment_method=(
                    _APP_METHODS.get(method.method, method.method.value.lower())
                    if method.method is not None
                    else None
                ),
                title=method.name,
                is_recommended=method.is_recommended,
                plan_amount=price.plan_price,
                markup_percent=price.method_markup_percent,
                markup_amount=price.final_price - price.plan_price - price.min_amount_raise,
                min_amount_raise=price.min_amount_raise,
                final_amount=price.final_price,
            )
        )
    return list(rows.values())

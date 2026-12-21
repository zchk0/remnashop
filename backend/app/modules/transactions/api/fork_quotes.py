"""Read-only device price adapter. Telegram owns checkout and the consent dialog."""

import os
import secrets
from typing import Any, Literal, Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.db.uow import UnitOfWork
from app.modules.pricing import PricingRepository
from app.modules.settings import SettingsRepository
from app.modules.subscriptions import SubscriptionRepository, get_owned_target
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.dto import ListPaymentMethodsDto, PaymentMethodDto, QuoteCheckoutDto
from app.modules.transactions.pricing import quote_price
from app.modules.transactions.usecases import ListPaymentMethodsUseCase, QuoteCheckoutUseCase
from app.modules.users import UserDto, UserRepository

router = APIRouter(include_in_schema=False)


class PlanRequest(BaseModel):
    user_id: int = Field(gt=0)
    plan_id: int = Field(gt=0)
    code: Optional[str] = None
    days: list[int] = Field(min_length=1, max_length=50)
    purchase: Literal["NEW", "RENEW", "CHANGE"]
    target: Optional[int] = Field(default=None, gt=0)


def group_methods(rows: list[tuple[Any, Any]]) -> list[dict]:
    groups: dict[str, dict[str, Any]] = {}
    for method, quote in rows:
        kind = method.method.value.lower() if method.method else None
        entry = groups.setdefault(
            method.gateway_type,
            {
                "gateway_type": method.gateway_type.value,
                "currency": method.currency.value,
                "original_amount": str(quote.base_price),
                "discount_percent": quote.discount_percent,
                "plan_discount_percent": quote.plan_discount_percent,
                "credit_days": quote.change_credit_days,
                "change_credit": str(quote.change_credit),
                "is_recommended": False,
                "options": [],
            },
        )
        if kind is None or not entry["options"]:
            entry["final_amount"] = str(quote.final_price)
        entry["is_recommended"] |= method.is_recommended
        entry["options"].append(
            {
                "payment_method": {"sberpay": "sberbank", "tpay": "tinkoff_bank"}.get(
                    kind or "", kind
                ),
                "title": method.name,
                "is_recommended": method.is_recommended,
                "plan_amount": str(quote.plan_price),
                "markup_percent": str(quote.method_markup_percent),
                "markup_amount": str(quote.final_price - quote.plan_price - quote.min_amount_raise),
                "min_amount_raise": str(quote.min_amount_raise),
                "final_amount": str(quote.final_price),
            }
        )
    return list(groups.values())


def _check_device_key(authorization: str) -> None:
    key = os.environ.get("PILOT_DEVICE_KEY")
    if not key or not secrets.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(403)


async def _change_quotes(
    payload: PlanRequest,
    actor: UserDto,
    available: list[PaymentMethodDto],
    quote: QuoteCheckoutUseCase,
) -> dict[str, list[dict]]:
    # Credit may depend on live usage. Keep the full checkout calculation.
    result = {}
    for days in dict.fromkeys(payload.days):
        rows = []
        for method in available:
            price = await quote(
                actor,
                QuoteCheckoutDto(
                    plan_id=payload.plan_id,
                    duration_days=days,
                    currency=method.currency,
                    plan_code=payload.code,
                    gateway_type=method.gateway_type,
                    payment_method=method.method,
                    change_subscription_id=payload.target,
                ),
            )
            rows.append((method, price))
        result[str(days)] = group_methods(rows)
    return result


@router.post("/internal/device-quotes")
@inject
async def device_quotes(
    payload: PlanRequest,
    users: FromDishka[UserRepository],
    settings: FromDishka[SettingsRepository],
    methods: FromDishka[ListPaymentMethodsUseCase],
    quote: FromDishka[QuoteCheckoutUseCase],
    pricer: FromDishka[CheckoutPricer],
    subscriptions: FromDishka[SubscriptionRepository],
    pricing: FromDishka[PricingRepository],
    uow: FromDishka[UnitOfWork],
    authorization: str = Header(""),
) -> dict:
    _check_device_key(authorization)
    actor = await users.find_by_id(payload.user_id)
    if not actor or actor.deleted_at or actor.is_blocked:
        raise HTTPException(403)
    if (payload.purchase == "NEW") != (payload.target is None):
        raise HTTPException(422)
    username = (await settings.get_bot_settings()).username
    result: dict[str, Any] = {"username": username, "methods": {}}
    if not username or not (await settings.get_access_settings()).payments_enabled:
        return result
    available = await methods(actor, ListPaymentMethodsDto(in_telegram=True, split_methods=True))
    if not available:
        return result
    # One request describes a single plan. Its eligibility, rates and gateway
    # rules are common to all periods, but never shared across requests/users.
    async with uow:
        plan, user = await pricer.load_purchasable_plan(
            actor.id,
            payload.plan_id,
            payload.code,
            payload.target if payload.purchase == "RENEW" else None,
        )
        if payload.purchase == "CHANGE" and payload.target is not None:
            target = await get_owned_target(subscriptions, payload.target, actor.id)
            if target.plan_snapshot.plan_id == plan.id:
                # The legacy catalog also lists the current unlimited plan.
                # It cannot be changed to itself. Do not issue a payment link.
                return {"username": None, "methods": {}}
    if (
        payload.purchase == "CHANGE"
        and (await settings.get_shop_settings()).plan_change_credit_enabled
    ):
        result["methods"] = await _change_quotes(payload, actor, available, quote)
        return result
    async with uow:
        rates = await pricing.get_rate_table()
        uses = await pricer.plan_discount_uses(plan, user.id)
        fees = [
            (
                method,
                await pricer.method_markup(method.gateway_type, method.method),
                await pricer.gateway_min_amount(method.gateway_type, method.currency),
            )
            for method in available
        ]
    user = await pricer.drop_dead_promocode_discounts(user)
    for days in dict.fromkeys(payload.days):
        rows = []
        for method, markup, minimum in fees:
            price = quote_price(
                plan,
                days,
                method.currency,
                user,
                rates,
                method_markup_percent=markup,
                gateway_min_amount=minimum,
                plan_discount_uses=uses,
            )
            rows.append((method, price))
        result["methods"][str(days)] = group_methods(rows)
    return result

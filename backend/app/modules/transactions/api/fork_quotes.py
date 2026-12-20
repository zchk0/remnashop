"""Read-only device price adapter. Telegram owns checkout and the consent dialog."""

import os
import secrets
from typing import Any, Literal, Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.modules.settings import SettingsRepository
from app.modules.transactions.dto import ListPaymentMethodsDto, QuoteCheckoutDto
from app.modules.transactions.usecases import ListPaymentMethodsUseCase, QuoteCheckoutUseCase
from app.modules.users import UserRepository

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


@router.post("/internal/device-quotes")
@inject
async def device_quotes(
    payload: PlanRequest,
    users: FromDishka[UserRepository],
    settings: FromDishka[SettingsRepository],
    methods: FromDishka[ListPaymentMethodsUseCase],
    quote: FromDishka[QuoteCheckoutUseCase],
    authorization: str = Header(""),
) -> dict:
    key = os.environ.get("PILOT_DEVICE_KEY")
    if not key or not secrets.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(403)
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
                    renew_subscription_id=payload.target if payload.purchase == "RENEW" else None,
                    change_subscription_id=payload.target if payload.purchase == "CHANGE" else None,
                ),
            )
            rows.append((method, price))
        result["methods"][str(days)] = group_methods(rows)
    return result

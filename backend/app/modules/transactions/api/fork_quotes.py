"""Prices for the old device service. The native operation calls the usecase itself."""

import os
import secrets
from typing import Any, Literal, Optional, Union

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.db.uow import UnitOfWork
from app.core.enums import PurchaseType
from app.modules.transactions.device_quote_response import device_methods
from app.modules.transactions.dto import CataloguePlanDto, PlanQuotesDto
from app.modules.transactions.usecases import QuoteCatalogueUseCase
from app.modules.users import UserRepository

router = APIRouter(include_in_schema=False)


class PlanItem(BaseModel):
    plan_id: int = Field(gt=0)
    code: Optional[str] = None
    days: list[int] = Field(min_length=1, max_length=50)
    purchase: Literal["NEW", "RENEW", "CHANGE"]
    target: Optional[int] = Field(default=None, gt=0)


class PlanRequest(PlanItem):
    user_id: int = Field(gt=0)


class CatalogRequest(BaseModel):
    user_id: int = Field(gt=0)
    plans: list[PlanItem] = Field(min_length=1, max_length=100)


def _check_device_key(authorization: str) -> None:
    key = os.environ.get("PILOT_DEVICE_KEY")
    if not key or not secrets.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(403)


def _plan_answer(username: Optional[str], quotes: PlanQuotesDto) -> dict[str, Any]:
    return {
        "username": username if quotes.is_sold else None,
        "methods": {str(days): device_methods(rows) for days, rows in quotes.durations.items()},
    }


@router.post("/internal/device-quotes")
@inject
async def device_quotes(
    payload: Union[PlanRequest, CatalogRequest],
    users: FromDishka[UserRepository],
    quote_catalogue_use_case: FromDishka[QuoteCatalogueUseCase],
    uow: FromDishka[UnitOfWork],
    authorization: str = Header(""),
) -> dict[str, Any]:
    _check_device_key(authorization)
    async with uow:
        actor = await users.find_by_id(payload.user_id)
    if not actor or actor.deleted_at or actor.is_blocked:
        raise HTTPException(403)
    plans = payload.plans if isinstance(payload, CatalogRequest) else [payload]
    if len({item.plan_id for item in plans}) != len(plans) or any(
        (item.purchase == "NEW") != (item.target is None) for item in plans
    ):
        raise HTTPException(422)
    result = await quote_catalogue_use_case(
        actor,
        [
            CataloguePlanDto(
                plan_id=item.plan_id,
                days=item.days,
                purchase=PurchaseType(item.purchase),
                target_id=item.target,
                code=item.code,
            )
            for item in plans
        ],
    )
    if isinstance(payload, PlanRequest):
        quotes = result.plans[payload.plan_id]
        if quotes.refusal is not None:
            raise quotes.refusal
        return _plan_answer(result.bot_username, quotes)
    refused = any(quotes.refusal is not None for quotes in result.plans.values())
    return {
        "plans": {
            str(plan_id): _plan_answer(result.bot_username, quotes)
            for plan_id, quotes in result.plans.items()
        },
        "cacheable": not refused and not result.depends_on_usage,
    }

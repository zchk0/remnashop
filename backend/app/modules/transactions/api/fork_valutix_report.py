"""Valutix settlement report based on provider receipts and local order references."""

import asyncio
import os
import secrets
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Any, Optional
from uuid import UUID

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from httpx import HTTPError, HTTPStatusError
from pydantic import AwareDatetime, BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import LockError, RedisError
from sqlalchemy import Row, select

from app.api.dependencies.admin import require_admin
from app.api.dependencies.public import forbid_cabinet_proxy
from app.core.actor import Actor
from app.core.db.models.transaction import Transaction
from app.core.db.uow import UnitOfWork
from app.core.enums import PaymentGatewayType
from app.core.security.permissions import Permission, PermissionPolicy
from app.modules.gateways import GatewayRepository
from app.modules.settings import SettingsRepository
from app.modules.transactions.gateways.base import PaymentHttpClient

admin = APIRouter(prefix="/api/v1/transactions/valutix-report", include_in_schema=False)
legacy = APIRouter(prefix="/api/v1/reports/valutix", include_in_schema=False)
PAGE_SIZE = 6
REF_PAGE_SIZE = 250
KEY = "valutix:report:lookup"


class OrderReceipt(BaseModel):
    id: UUID
    status: str
    currency: str
    is_test: bool = Field(alias="isTest", strict=True)
    created_at: AwareDatetime = Field(alias="createdAt")
    payment_type: Optional[str] = Field(default=None, alias="paymentType")
    amount: Optional[Decimal] = None
    commission: Optional[Decimal] = None
    settlement_currency: Optional[str] = Field(default=None, alias="settlementCurrency")
    received: Optional[Decimal] = None


def require_legacy_report_token(request: Request, x_valutix_report_token: str = Header("")) -> None:
    forbid_cabinet_proxy(request)
    expected = os.environ.get("VALUTIX_REPORT_TOKEN")
    if not expected or not secrets.compare_digest(
        x_valutix_report_token.encode(), expected.encode()
    ):
        raise HTTPException(401, "Invalid Valutix report token")


def require_revenue(actor: Actor = Depends(require_admin)) -> None:
    PermissionPolicy.require(actor, Permission.ANALYTICS_REVENUE_VIEW)


def period_window(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    if not timedelta(0) < end - start <= timedelta(days=31):
        raise HTTPException(422, "Invalid Valutix report period")
    buffer = timedelta(hours=1)
    return start.astimezone(UTC) - buffer, end.astimezone(UTC) + buffer


def retry_seconds(value: Optional[str]) -> int:
    if value:
        try:
            if value.strip().isascii() and value.strip().isdecimal():
                return max(1, int(value))
            at = parsedate_to_datetime(value)
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            return max(1, ceil((at - datetime.now(UTC)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


def throttled(seconds: int) -> HTTPException:
    return HTTPException(
        429, "Valutix order lookup is throttled", headers={"Retry-After": str(seconds)}
    )


async def receipt(
    http: PaymentHttpClient, redis: Redis, api_key: str, payment_id: UUID
) -> OrderReceipt:
    try:
        async with redis.lock(KEY + ":lock", timeout=25, blocking=False):
            cooldown = await redis.pttl(KEY + ":cooldown")
            if cooldown >= 0:
                raise throttled(max(1, ceil(cooldown / 1000)))
            interval = await redis.pttl(KEY + ":interval")
            if interval > 0:
                await asyncio.sleep(interval / 1000)
            await redis.psetex(KEY + ":interval", 2000, "1")
            try:
                response = await http.get(
                    f"https://api.panel.valutix.kz/v1/orders/{payment_id}",
                    headers={"X-Api-Token": api_key},
                    timeout=18,
                )
                response.raise_for_status()
            except HTTPStatusError as error:
                if error.response.status_code == 429:
                    wait = retry_seconds(error.response.headers.get("Retry-After"))
                    await redis.set(KEY + ":cooldown", "1", ex=wait)
                    raise throttled(wait) from None
                raise HTTPException(502, "Valutix order lookup failed") from None
            result = OrderReceipt.model_validate_json(response.content)
            if result.id != payment_id:
                raise ValueError("Unexpected Valutix order")
            return result
    except LockError:
        raise throttled(2) from None
    except RedisError:
        raise HTTPException(503, "Valutix report temporarily unavailable") from None
    except (HTTPError, ValueError):
        raise HTTPException(502, "Invalid or unavailable Valutix order") from None


async def references(
    repo: GatewayRepository, start: datetime, end: datetime, cursor: int, size: int
) -> tuple[Sequence[Row[Any]], Optional[int]]:
    rows = (
        await repo.session.execute(
            select(Transaction.id, Transaction.external_payment_id, Transaction.updated_at)
            .where(
                Transaction.gateway_type == PaymentGatewayType.VALUTIX,
                Transaction.external_payment_id.is_not(None),
                Transaction.final_price > 0,
                Transaction.is_test.is_(False),
                Transaction.created_at >= start,
                Transaction.created_at < end,
                Transaction.id > cursor,
            )
            .order_by(Transaction.id)
            .limit(size + 1)
        )
    ).all()
    return rows[:size], (rows[size - 1].id if len(rows) > size else None)


async def gateway_token(repo: GatewayRepository) -> str:
    settings = await repo.get_raw_settings(PaymentGatewayType.VALUTIX)
    if not settings.get("api_key"):
        raise HTTPException(503, "Valutix is not configured")
    return str(settings["api_key"])


def provider_id(value: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError):
        raise HTTPException(502, "Stored Valutix order has an invalid ID") from None


def settlement(order: OrderReceipt, start: datetime, end: datetime) -> Optional[Decimal]:
    if order.status != "COMPLETED" or order.is_test or order.currency != "RUB":
        return None
    if not start <= order.created_at < end:
        return None
    if order.settlement_currency not in (None, "RUB"):
        raise HTTPException(502, "Valutix order settled in another currency")
    if order.received is None or not order.received.is_finite() or order.received < 0:
        raise HTTPException(502, "Valutix order has no valid settlement amount")
    return order.received


@admin.get("", dependencies=[Depends(require_revenue)])
@legacy.get("", dependencies=[Depends(require_legacy_report_token)])
@inject
async def report(
    response: Response,
    from_date: AwareDatetime,
    until_date: AwareDatetime,
    repo: FromDishka[GatewayRepository],
    http: FromDishka[PaymentHttpClient],
    redis: FromDishka[Redis],
    uow: FromDishka[UnitOfWork],
    cursor: int = Query(0, ge=0, le=2**31 - 1),
) -> dict:
    return await calculate_report(response, from_date, until_date, repo, http, redis, uow, cursor)


@admin.get("/days", dependencies=[Depends(require_revenue)])
@inject
async def report_days(
    response: Response,
    from_day: date,
    through_day: date,
    repo: FromDishka[GatewayRepository],
    settings: FromDishka[SettingsRepository],
    http: FromDishka[PaymentHttpClient],
    redis: FromDishka[Redis],
    uow: FromDishka[UnitOfWork],
    cursor: int = Query(0, ge=0, le=2**31 - 1),
) -> dict:
    if through_day == date.max:
        raise HTTPException(422, "Invalid Valutix report period")
    async with uow:
        zone = (await settings.get_shop_settings()).zone
    start = datetime.combine(from_day, time.min, tzinfo=zone)
    end = datetime.combine(through_day + timedelta(days=1), time.min, tzinfo=zone)
    return await calculate_report(response, start, end, repo, http, redis, uow, cursor)


async def calculate_report(
    response: Response,
    from_date: datetime,
    until_date: datetime,
    repo: GatewayRepository,
    http: PaymentHttpClient,
    redis: Redis,
    uow: UnitOfWork,
    cursor: int,
) -> dict:
    start, end = period_window(from_date, until_date)
    async with uow:
        rows, next_cursor = await references(repo, start, end, cursor, PAGE_SIZE)
        api_key = await gateway_token(repo)
    total = Decimal(0)
    count = 0
    try:
        async with asyncio.timeout(24):
            for row in rows:
                order = await receipt(http, redis, api_key, provider_id(row.external_payment_id))
                received = settlement(order, from_date, until_date)
                if received is not None:
                    total += received
                    count += 1
    except TimeoutError:
        raise HTTPException(504, "Valutix report timed out") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "total_received_rub": str(total),
        "completed_payments": count,
        "next_cursor": next_cursor,
    }


@legacy.get("/orders", dependencies=[Depends(require_legacy_report_token)])
@inject
async def order_refs(
    response: Response,
    from_date: AwareDatetime,
    until_date: AwareDatetime,
    repo: FromDishka[GatewayRepository],
    uow: FromDishka[UnitOfWork],
    cursor: int = Query(0, ge=0, le=2**31 - 1),
) -> dict:
    start, end = period_window(from_date, until_date)
    async with uow:
        rows, next_cursor = await references(repo, start, end, cursor, REF_PAGE_SIZE)
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "orders": [
            {"id": provider_id(row.external_payment_id), "revision": row.updated_at} for row in rows
        ],
        "next_cursor": next_cursor,
    }


@legacy.get("/orders/{order_id}", dependencies=[Depends(require_legacy_report_token)])
@inject
async def order_detail(
    response: Response,
    order_id: UUID,
    repo: FromDishka[GatewayRepository],
    http: FromDishka[PaymentHttpClient],
    redis: FromDishka[Redis],
    uow: FromDishka[UnitOfWork],
) -> OrderReceipt:
    async with uow:
        reference = await repo.session.scalar(
            select(Transaction.id).where(
                Transaction.gateway_type == PaymentGatewayType.VALUTIX,
                Transaction.external_payment_id == str(order_id),
                Transaction.final_price > 0,
                Transaction.is_test.is_(False),
            )
        )
        if reference is None:
            raise HTTPException(404, "Valutix order not found in Remnashop")
        api_key = await gateway_token(repo)
    response.headers["Cache-Control"] = "private, no-store"
    return await receipt(http, redis, api_key, order_id)

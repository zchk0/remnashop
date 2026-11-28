import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Annotated
from uuid import UUID

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from httpx import HTTPError, HTTPStatusError
from loguru import logger
from pydantic import AwareDatetime, BaseModel
from redis.asyncio import Redis
from redis.exceptions import LockError, RedisError

from src.application.common.dao import TransactionDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.config import AppConfig
from src.core.constants import API_V1
from src.core.enums import Currency, PaymentGatewayType
from src.core.exceptions import GatewayNotConfiguredError
from src.infrastructure.payment_gateways.valutix import ValutixGateway, ValutixOrder

router = APIRouter(prefix=API_V1 + "/reports", include_in_schema=False)

PAGE_SIZE = 6
ORDER_REF_PAGE_SIZE = 250
CHECKOUT_DATE_BUFFER = timedelta(hours=1)
LOOKUP_INTERVAL_MS = 2_000
DEFAULT_RETRY_SECONDS = 60
LOOKUP_LOCK = "valutix:report:lookup:lock"
LOOKUP_INTERVAL = "valutix:report:lookup:interval"
LOOKUP_COOLDOWN = "valutix:report:lookup:cooldown"
Cursor = Annotated[int, Query(ge=0, le=2**31 - 1)]


class ValutixReportPage(BaseModel):
    total_received_rub: Decimal
    completed_payments: int
    next_cursor: int | None


class ValutixOrderRef(BaseModel):
    id: UUID
    revision: datetime


class ValutixOrderRefPage(BaseModel):
    orders: list[ValutixOrderRef]
    next_cursor: int | None


@inject
async def require_report_token(
    config: FromDishka[AppConfig],
    token: Annotated[str, Header(alias="X-Valutix-Report-Token")] = "",
) -> None:
    expected = config.valutix_report_token
    if not expected or not secrets.compare_digest(
        token.encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid Valutix report token")


def _checkout_window(from_date: datetime, until_date: datetime) -> tuple[datetime, datetime]:
    if not timedelta(0) < until_date - from_date <= timedelta(days=31):
        raise HTTPException(status_code=422, detail="Invalid Valutix report period")
    # Use the provider's createdAt for the report, including checkouts straddling midnight.
    return from_date - CHECKOUT_DATE_BUFFER, until_date + CHECKOUT_DATE_BUFFER


async def _get_gateway(gateway_provider: GetPaymentGatewayInstance) -> ValutixGateway:
    try:
        gateway = await gateway_provider.for_webhook(PaymentGatewayType.VALUTIX)
    except GatewayNotConfiguredError:
        raise HTTPException(
            status_code=503, detail="Valutix is not configured in Remnashop"
        ) from None
    if not isinstance(gateway, ValutixGateway):
        raise HTTPException(status_code=503, detail="Valutix is not configured in Remnashop")
    return gateway


def _retry_seconds(retry_after: str | None) -> int:
    if retry_after is not None:
        try:
            if retry_after.strip().isascii() and retry_after.strip().isdecimal():
                return max(1, int(retry_after))
            retry_at = parsedate_to_datetime(retry_after)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(1, ceil((retry_at - datetime.now(UTC)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            pass
    return DEFAULT_RETRY_SECONDS


def _rate_limit(seconds: int) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Valutix order lookup is throttled",
        headers={"Retry-After": str(seconds), "Cache-Control": "private, no-store"},
    )


async def _lookup_order(gateway: ValutixGateway, redis: Redis, order_id: UUID) -> ValutixOrder:
    try:
        async with redis.lock(LOOKUP_LOCK, timeout=25, blocking=False):
            async with asyncio.timeout(20):
                cooldown_ms = await redis.pttl(LOOKUP_COOLDOWN)
                if cooldown_ms >= 0:
                    raise _rate_limit(max(1, ceil(cooldown_ms / 1000)))
                interval_ms = await redis.pttl(LOOKUP_INTERVAL)
                if interval_ms > 0:
                    await asyncio.sleep(interval_ms / 1000)
                await redis.psetex(LOOKUP_INTERVAL, LOOKUP_INTERVAL_MS, "1")
                try:
                    return await gateway.get_order(order_id)
                except HTTPStatusError as error:
                    if error.response.status_code != 429:
                        raise
                    retry = _retry_seconds(error.response.headers.get("Retry-After"))
                    await redis.set(LOOKUP_COOLDOWN, "1", ex=retry)
                    logger.warning("Valutix suspended report lookups for {} seconds", retry)
                    raise _rate_limit(retry) from None
    except LockError:
        raise _rate_limit(2) from None
    except RedisError:
        logger.warning("Valutix report lookup coordination is unavailable")
        raise HTTPException(
            status_code=503, detail="Valutix report temporarily unavailable"
        ) from None
    except HTTPStatusError as error:
        upstream_status = error.response.status_code
        logger.warning("Valutix report lookup returned HTTP {}", upstream_status)
        raise HTTPException(
            status_code=502, detail=f"Valutix API returned HTTP {upstream_status}"
        ) from None
    except (HTTPError, TimeoutError, ValueError) as error:
        logger.warning("Valutix report lookup failed ({})", type(error).__name__)
        raise HTTPException(
            status_code=502, detail="Valutix order data is unavailable or invalid"
        ) from None


@router.get("/valutix/orders", dependencies=[Depends(require_report_token)])
@inject
async def list_valutix_orders(
    response: Response,
    from_date: AwareDatetime,
    until_date: AwareDatetime,
    transaction_dao: FromDishka[TransactionDao],
    cursor: Cursor = 0,
) -> ValutixOrderRefPage:
    start, end = _checkout_window(from_date, until_date)
    candidates = await transaction_dao.list_valutix_order_refs(
        start, end, cursor, ORDER_REF_PAGE_SIZE + 1
    )
    page = candidates[:ORDER_REF_PAGE_SIZE]
    response.headers["Cache-Control"] = "private, no-store"
    return ValutixOrderRefPage(
        orders=[ValutixOrderRef(id=order_id, revision=revision) for _, order_id, revision in page],
        next_cursor=page[-1][0] if len(candidates) > ORDER_REF_PAGE_SIZE else None,
    )


@router.get("/valutix/orders/{order_id}", dependencies=[Depends(require_report_token)])
@inject
async def get_valutix_order(
    response: Response,
    order_id: UUID,
    gateway_provider: FromDishka[GetPaymentGatewayInstance],
    transaction_dao: FromDishka[TransactionDao],
    uow: FromDishka[UnitOfWork],
    redis: FromDishka[Redis],
) -> ValutixOrder:
    async with uow:
        transaction = await transaction_dao.get_by_payment_id(order_id)
        if (
            transaction is None
            or transaction.gateway_type != PaymentGatewayType.VALUTIX
            or transaction.pricing.final_amount <= 0
        ):
            raise HTTPException(status_code=404, detail="Valutix order not found in Remnashop")
        gateway = await _get_gateway(gateway_provider)
        await uow.commit()
    order = await _lookup_order(gateway, redis, order_id)
    response.headers["Cache-Control"] = "private, no-store"
    return order


@router.get("/valutix", dependencies=[Depends(require_report_token)])
@inject
async def get_valutix_report(
    response: Response,
    from_date: AwareDatetime,
    until_date: AwareDatetime,
    gateway_provider: FromDishka[GetPaymentGatewayInstance],
    transaction_dao: FromDishka[TransactionDao],
    uow: FromDishka[UnitOfWork],
    redis: FromDishka[Redis],
    cursor: Cursor = 0,
) -> ValutixReportPage:
    start, end = _checkout_window(from_date, until_date)
    async with uow:
        gateway = await _get_gateway(gateway_provider)
        candidates = await transaction_dao.list_valutix_order_refs(
            start, end, cursor, PAGE_SIZE + 1
        )
        await uow.commit()

    total_received = Decimal(0)
    completed_payments = 0
    rub = Currency.RUB.value
    try:
        async with asyncio.timeout(24):
            for _, order_id, _ in candidates[:PAGE_SIZE]:
                order = await _lookup_order(gateway, redis, order_id)
                if (
                    order.status != "COMPLETED"
                    or order.is_test
                    or order.currency != rub
                    or not from_date <= order.created_at < until_date
                ):
                    continue
                if order.settlement_currency not in (None, rub):
                    raise HTTPException(
                        status_code=502, detail="Valutix order settled in another currency"
                    )
                if order.received is None:
                    raise HTTPException(
                        status_code=502, detail="Completed Valutix order has no received amount"
                    )
                total_received += order.received
                completed_payments += 1
    except TimeoutError:
        raise HTTPException(status_code=504, detail="Valutix report timed out") from None

    response.headers["Cache-Control"] = "private, no-store"
    return ValutixReportPage(
        total_received_rub=total_received,
        completed_payments=completed_payments,
        next_cursor=candidates[PAGE_SIZE - 1][0] if len(candidates) > PAGE_SIZE else None,
    )

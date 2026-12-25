"""Private Telegram enrollment and merchant callback for Platega automatic payments."""

import os
import secrets
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal, Optional, cast
from uuid import UUID

import orjson
from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Header, HTTPException
from httpx import HTTPError
from pydantic import BaseModel, Field

from app.api.dependencies.admin import require_admin
from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.enums import (
    Currency,
    LegalDocumentKind,
    Locale,
    PaymentGatewayType,
    PurchaseChannel,
    PurchaseType,
)
from app.core.exceptions import PaymentGatewayError
from app.core.security.permissions import Permission, PermissionPolicy
from app.modules.gateways import GatewayRepository
from app.modules.legal import LegalRepository, ListVisibleLegalDocumentsUseCase
from app.modules.settings import SettingsRepository
from app.modules.subscriptions import (
    PlanSnapshot,
    PurchaseEligibility,
    PurchaseSubscriptionDispatch,
    SubscriptionRepository,
)
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.dto import WebhookRequest
from app.modules.transactions.gateways.base import WebhookAck
from app.modules.transactions.gateways.common import to_decimal
from app.modules.transactions.gateways.factory import PaymentGatewayFactory
from app.modules.transactions.gateways.fork_platega import is_subscription_payment
from app.modules.transactions.gateways.fork_platega_autopay import (
    GATEWAY,
    Mandates,
    checkout_target,
    mark_cancelled,
    owned,
    record_charge,
    update_status,
)
from app.modules.transactions.gateways.platega import PlategaGateway
from app.modules.transactions.gateways.registry import gateway_currency
from app.modules.transactions.repository import TransactionRepository
from app.modules.users import UserDto, UserRepository

router = APIRouter(include_in_schema=False)


class AutopayRequest(BaseModel):
    telegram_id: int = Field(gt=0, le=2**63 - 1)
    action: Literal["list", "offer", "accept", "cancel"]
    target: Optional[int] = Field(default=None, gt=0, le=2**31 - 1)
    purchase_type: PurchaseType = PurchaseType.RENEW
    plan_id: Optional[int] = Field(default=None, gt=0, le=2**31 - 1)
    days: Optional[int] = Field(default=None, ge=0, le=1095)
    plan_code: Optional[str] = Field(default=None, max_length=128)
    key: Optional[UUID] = None


def require_pilot_token(authorization: str) -> None:
    key = os.environ.get("PILOT_DEVICE_KEY")
    if not key or not secrets.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(403)


async def shop_terms(documents: ListVisibleLegalDocumentsUseCase, language: Locale) -> list[int]:
    return sorted(
        revision.id
        for revision in await documents.execute(PurchaseChannel.BOT, language)
        if revision.kind is not LegalDocumentKind.RECURRING_TERMS
    )


async def open_offer(
    mandates: Mandates,
    payload: AutopayRequest,
    actor: UserDto,
    merchant: str,
    subscriptions: SubscriptionRepository,
    pricer: CheckoutPricer,
    eligibility: PurchaseEligibility,
    revisions: Sequence[int],
) -> dict:
    kind = payload.purchase_type
    if kind not in {PurchaseType.NEW, PurchaseType.CHANGE, PurchaseType.RENEW}:
        raise HTTPException(422, "Unsupported Platega purchase type")
    if (kind is PurchaseType.NEW) != (payload.target is None):
        raise HTTPException(422, "Invalid target for this purchase")
    previous = None
    plan_id, days = payload.plan_id, payload.days
    known_squads = await pricer.known_squads()
    async with mandates.uow:
        if kind is PurchaseType.NEW:
            await eligibility.assert_below_cap(
                actor.id, pending=await eligibility.open_new_orders(actor.id)
            )
        else:
            sub = await checkout_target(subscriptions, payload.target, actor.id, None, kind)
            await mandates.assert_available(sub.id)
            if kind is PurchaseType.RENEW:
                plan_id = sub.plan_snapshot.plan_id
                days = sub.plan_snapshot.duration_days if days is None else days
            else:
                previous = sub.plan_snapshot
                if plan_id == previous.plan_id:
                    raise HTTPException(409, "Choose a different plan")
        if plan_id is None or not days:
            raise HTTPException(409, "Choose a fixed paid duration")
        plan, user = await pricer.load_purchasable_plan(
            actor.id,
            plan_id,
            payload.plan_code,
            payload.target if kind is PurchaseType.RENEW else None,
            known_squads=known_squads,
        )
    if (
        plan.is_trial
        or not plan.allow_renewal
        or not any(d.days == days and not d.is_free for d in plan.sellable_durations())
    ):
        raise HTTPException(409, "The plan does not offer a paid renewable duration")
    # A one-use discount can't set the recurring charge for every month.
    user = await pricer.drop_dead_promocode_discounts(user)
    user = user.model_copy(update={"purchase_discount": 0, "purchase_discount_promocode_id": None})
    quote = await pricer.quote(
        plan,
        days,
        Currency.RUB,
        user,
        method_markup_percent=await pricer.method_markup(GATEWAY, None),
        gateway_min_amount=await pricer.gateway_min_amount(GATEWAY, Currency.RUB),
    )
    if quote.final_price <= 0 or quote.final_price != quote.final_price.to_integral_value():
        raise HTTPException(409, "The plan does not have a supported recurring price")
    snapshot = PlanSnapshot.from_plan(
        plan, price_paid=quote.plan_price, currency=Currency.RUB, duration_days=days
    )
    try:
        async with mandates.uow:
            return await mandates.offer(
                actor.id,
                payload.target,
                merchant,
                snapshot,
                quote,
                actor.language,
                purchase_type=kind,
                previous_plan=previous,
                plan_code=payload.plan_code,
                revisions=revisions,
            )
    except ValueError as error:
        raise HTTPException(409, "This duration cannot be charged by Platega") from error


@router.post("/internal/platega-autopay")
@inject
async def autopay(
    payload: AutopayRequest,
    users: FromDishka[UserRepository],
    subscriptions: FromDishka[SubscriptionRepository],
    gateways: FromDishka[GatewayRepository],
    settings: FromDishka[SettingsRepository],
    eligibility: FromDishka[PurchaseEligibility],
    visible_documents: FromDishka[ListVisibleLegalDocumentsUseCase],
    legal: FromDishka[LegalRepository],
    pricer: FromDishka[CheckoutPricer],
    factory: FromDishka[PaymentGatewayFactory],
    uow: FromDishka[UnitOfWork],
    authorization: str = Header(""),
) -> dict:
    require_pilot_token(authorization)
    mandates = Mandates(uow)
    feature = os.environ.get("PILOT_PLATEGA_AUTOPAY") == "1"
    async with uow:
        actor = await users.find_by_telegram_id(payload.telegram_id)
        if not actor or actor.deleted_at:
            raise HTTPException(404, "User not found")
        row = await gateways.get_by_type(GATEWAY)
        values = await gateways.get_raw_settings(GATEWAY)
        can_offer = (
            feature
            and not actor.is_blocked
            and row.is_active
            and row.is_configured
            and row.offered_in(in_telegram=True)
            and gateway_currency(GATEWAY, values) is Currency.RUB
            and (await settings.get_access_settings()).payments_enabled
        )
        if payload.action == "list":
            options = []
            if can_offer:
                options = [
                    {"id": sub.id, "name": sub.plan_snapshot.name}
                    for sub in await subscriptions.get_live_by_user(actor.id)
                    if owned(sub, actor.id, sub.plan_snapshot.plan_id)
                    and sub.plan_snapshot.duration_days > 0
                ]
            return {"mandates": await mandates.open_for(actor.id), "options": options}
    if payload.action != "cancel" and not can_offer:
        raise HTTPException(409, "Platega recurring payments are unavailable")
    merchant = values.get("merchant_id")
    if not merchant or not values.get("api_key"):
        raise HTTPException(503, "Platega merchant is unavailable")
    provider = cast(PlategaGateway, factory.build(GATEWAY, values)).subscriptions
    revisions = (
        await shop_terms(visible_documents, actor.language) if payload.action != "cancel" else []
    )
    if payload.action == "offer":
        return await open_offer(
            mandates, payload, actor, merchant, subscriptions, pricer, eligibility, revisions
        )
    if payload.key is None:
        raise HTTPException(422, "Select an enrollment")
    if payload.action == "accept":
        return await mandates.accept(
            payload.key, actor, merchant, provider, eligibility, pricer, legal, revisions
        )
    try:
        return await mandates.cancel(payload.key, actor.id, merchant, provider)
    except (HTTPError, PaymentGatewayError, ValueError, KeyError) as error:
        raise HTTPException(502, "Platega has not confirmed cancellation") from error


class RecoverMandateRequest(BaseModel):
    provider_id: UUID


@router.post("/api/v1/transactions/platega-autopay/{key}/recover")
@inject
async def recover_enrollment(
    key: UUID,
    payload: RecoverMandateRequest,
    gateways: FromDishka[GatewayRepository],
    factory: FromDishka[PaymentGatewayFactory],
    uow: FromDishka[UnitOfWork],
    actor: Actor = Depends(require_admin),
) -> dict:
    PermissionPolicy.require(actor, Permission.TRANSACTIONS_RECURRING_CHECK)
    async with uow:
        values = await gateways.get_raw_settings(GATEWAY)
    merchant = values.get("merchant_id")
    if not merchant or not values.get("api_key"):
        raise HTTPException(503, "Platega merchant is unavailable")
    try:
        provider = cast(PlategaGateway, factory.build(GATEWAY, values)).subscriptions
        return await Mandates(uow).recover(key, payload.provider_id, merchant, provider)
    except (HTTPError, PaymentGatewayError, ValueError, KeyError) as error:
        raise HTTPException(502, "Could not verify the Platega subscription") from error


def recognize(request: WebhookRequest, gateway: PaymentGatewayType) -> Optional[dict]:
    if gateway is not GATEWAY:
        return None
    try:
        body = orjson.loads(request.body)
    except orjson.JSONDecodeError:
        return None
    return body if isinstance(body, dict) and is_subscription_payment(body) else None


def callback_references(body: dict) -> tuple[str, UUID, Optional[UUID]]:
    status = str(body.get("status", ""))
    lifecycle = status.startswith("SUBSCRIPTION_")
    try:
        subscription_id = UUID(
            str(body.get("subscriptionId") or (body.get("id") if lifecycle else None))
        )
        payment_id = None if lifecycle else UUID(str(body["id"]))
    except (ValueError, KeyError) as error:
        raise PaymentGatewayError("Missing or invalid recurring reference") from error
    return status, subscription_id, payment_id


async def recurring_callback(
    body: dict,
    request: WebhookRequest,
    gateways: GatewayRepository,
    factory: PaymentGatewayFactory,
    uow: UnitOfWork,
    transactions: TransactionRepository,
    dispatch: PurchaseSubscriptionDispatch,
) -> WebhookAck:
    async with uow:
        values = await gateways.get_raw_settings(GATEWAY)
    merchant = values.get("merchant_id") or ""
    secret = values.get("api_key") or ""
    if (
        not merchant
        or not secret
        or not (
            secrets.compare_digest(
                request.headers.get("x-merchantid", "").encode(), merchant.encode()
            )
            and secrets.compare_digest(
                request.headers.get("x-secret", "").encode(), secret.encode()
            )
        )
    ):
        raise PaymentGatewayError("Invalid Platega webhook credentials")
    status, subscription_id, payment_id = callback_references(body)

    mandates = Mandates(uow)
    async with uow:
        enrolled = await mandates.by_provider(subscription_id)
        if enrolled.merchant_id != merchant:
            raise PaymentGatewayError("Wrong merchant for this enrollment")
        expected_price = enrolled.terms["price"]

    provider = cast(PlategaGateway, factory.build(GATEWAY, values)).subscriptions
    try:
        subscription = await provider.read(subscription_id)
        charge_state = None
        if payment_id is not None and status in {"CONFIRMED", "CANCELED", "CHARGEBACKED"}:
            if (
                body.get("isTrial")
                or body.get("currency") != "RUB"
                or to_decimal(body.get("amount")) != Decimal(expected_price)
            ):
                raise PaymentGatewayError("Unexpected recurring trial or currency")
            charge_state = await provider.charge_status(payment_id, subscription_id, expected_price)
    except (HTTPError, ValueError, KeyError) as error:
        raise PaymentGatewayError("Could not verify Platega recurrence") from error

    async with uow:
        enrolled = await mandates.by_provider(subscription_id, lock=True)
        cancel_next = False
        if charge_state and payment_id is not None:
            cancel_next = await record_charge(
                enrolled,
                payment_id,
                charge_state,
                uow,
                transactions,
                dispatch,
            )
        update_status(enrolled, subscription)
        cancel_next = cancel_next and enrolled.status != "CANCELED"
        if cancel_next:
            enrolled.status = "CANCELING"
    if cancel_next:
        try:
            await provider.cancel(subscription_id)
        except (HTTPError, ValueError, KeyError) as error:
            raise PaymentGatewayError("Could not stop Platega renewal") from error
        async with uow:
            mark_cancelled(await mandates.by_provider(subscription_id, lock=True))
    return WebhookAck()

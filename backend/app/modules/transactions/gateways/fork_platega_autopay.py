"""Provider-managed Platega checkout, consent and renewal."""

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException
from httpx import HTTPError
from sqlalchemy import String, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.core.db.models.plan import Plan
from app.core.db.models.recurring_payment import RecurringPayment
from app.core.db.models.subscription_purchase_idempotency import SubscriptionPurchaseIdempotency
from app.core.db.models.transaction import Transaction
from app.core.db.uow import UnitOfWork
from app.core.enums import (
    Currency,
    DiscountSource,
    FulfillmentHold,
    LegalAcceptanceTrigger,
    Locale,
    PaymentGatewayType,
    PurchaseChannel,
    PurchaseType,
    SubscriptionStatus,
    TransactionStatus,
)
from app.core.exceptions import NotFoundError, PaymentGatewayError
from app.core.utils.time import datetime_now
from app.modules.legal import CreateLegalAcceptanceDto, LegalRepository
from app.modules.subscriptions import (
    PlanSnapshot,
    PurchaseEligibility,
    PurchaseSubscriptionDispatch,
    SubscriptionDto,
    SubscriptionRepository,
)
from app.modules.transactions.checkout_pricing import CheckoutPricer
from app.modules.transactions.dto import CreateTransactionDto, TransactionDto
from app.modules.transactions.fulfillment import dispatch_fulfillment
from app.modules.transactions.gateways.fork_platega import (
    PlategaSubscriptions,
    SubscriptionReceipt,
    subscription_interval,
)
from app.modules.transactions.gateways.mandates import OPEN, PlategaCharge, PlategaMandate
from app.modules.transactions.repository import TransactionRepository
from app.modules.users import UserDto

CAN_SETTLE = frozenset(
    {TransactionStatus.PENDING, TransactionStatus.CANCELED, TransactionStatus.FAILED}
)
INTERVALS = {"day": 1, "week": 2, "month": 3, "year": 4}
STATUS_MAP = {
    "pending": "PENDING",
    "active": "ACTIVE",
    "pastdue": "PAST_DUE",
    "cancelled": "CANCELED",
    "canceled": "CANCELED",
    "failed": "FAILED",
}
GATEWAY = PaymentGatewayType.PLATEGA
OFFER_LIFETIME = timedelta(minutes=10)


def consent_text(
    snapshot: PlanSnapshot,
    price: Decimal,
    unit: int,
    count: int,
    language: Locale,
    purchase_type: PurchaseType,
) -> str:
    if str(language).lower() == "ru":
        units = {1: "дн.", 2: "нед.", 3: "мес.", 4: "г."}
        action = {
            PurchaseType.NEW: "Первое списание оплачивает новую подписку.",
            PurchaseType.CHANGE: "Первое списание меняет выбранный тариф.",
            PurchaseType.RENEW: "Первое списание продлевает подписку.",
        }[purchase_type]
        return (
            f"{snapshot.name}\n{price} ₽ за списание, каждые {count} {units[unit]}\n"
            f"{action} Срок тарифа {snapshot.duration_days} дн.\n"
            "Дальнейшие списания автоматически продлевают этот тариф.\n"
            "Первое списание возможно после привязки счёта. Отмена через /autopay."
        )
    units = {1: "days", 2: "weeks", 3: "months", 4: "years"}
    action = {
        PurchaseType.NEW: "The first charge buys a new subscription.",
        PurchaseType.CHANGE: "The first charge changes the selected plan.",
        PurchaseType.RENEW: "The first charge renews the subscription.",
    }[purchase_type]
    return (
        f"{snapshot.name}\n{price} RUB per charge, every {count} {units[unit]}\n"
        f"{action} The plan period is {snapshot.duration_days} days.\n"
        "Future charges automatically renew this plan.\n"
        "The first charge may follow bank authorization. Cancel with /autopay."
    )


def public_state(row: PlategaMandate, fulfilled_id: Optional[int] = None) -> dict:
    return {
        "id": row.id,
        "consent_text": row.terms["consent_text"],
        "subscription_id": fulfilled_id or row.subscription_id,
        "status": row.status,
        "checkout_url": row.checkout_url if row.status == "PENDING" else None,
        "price": row.terms["price"],
        "days": row.terms["days"],
        "interval": row.terms["interval"],
        "count": row.terms["count"],
        "plan": row.terms["snapshot"]["name"],
        "next_charge_at": row.next_charge_at,
    }


def owned(
    sub: Optional[SubscriptionDto], actor_id: int, plan_id: int, *, allow_unlimited: bool = False
) -> bool:
    return (
        sub is not None
        and sub.user_id == actor_id
        and sub.status not in {SubscriptionStatus.DELETED, SubscriptionStatus.DISABLED}
        and sub.plan_snapshot.plan_id == plan_id
        and not sub.is_trial
        and (allow_unlimited or not sub.is_unlimited)
    )


def initial_purchase(row: PlategaMandate) -> PurchaseType:
    return PurchaseType(row.terms.get("purchase_type", PurchaseType.RENEW.value))


async def checkout_target(
    subscriptions: SubscriptionRepository,
    target: Optional[int],
    owner_id: int,
    plan_id: Optional[int],
    purchase_type: PurchaseType,
) -> SubscriptionDto:
    if target is None:
        raise HTTPException(422, "Missing subscription")
    try:
        sub = await subscriptions.get_by_id(target)
    except NotFoundError as error:
        raise HTTPException(404, "Subscription is not eligible") from error
    expected_plan = sub.plan_snapshot.plan_id if plan_id is None else plan_id
    if not owned(
        sub, owner_id, expected_plan, allow_unlimited=purchase_type is PurchaseType.CHANGE
    ):
        raise HTTPException(404, "Subscription is not eligible")
    return sub


class Mandates:
    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow
        self.session = uow.session

    async def get(self, key: UUID, *, lock: bool = False) -> PlategaMandate:
        stmt = select(PlategaMandate).where(PlategaMandate.id == key)
        if lock:
            stmt = stmt.with_for_update()
        row = await self.session.scalar(stmt.execution_options(populate_existing=True))
        if row is None:
            raise HTTPException(404, "Platega enrollment not found")
        return row

    async def by_provider(self, key: UUID, *, lock: bool = False) -> PlategaMandate:
        stmt = select(PlategaMandate).where(PlategaMandate.provider_id == key)
        if lock:
            stmt = stmt.with_for_update()
        row = await self.session.scalar(stmt.execution_options(populate_existing=True))
        if row is None:
            # Callback can precede saving the provider's creation response.
            raise HTTPException(503, "Unknown Platega subscription")
        return row

    async def open_for(self, actor_id: int) -> list:
        rows = await self.session.execute(
            select(
                PlategaMandate,
                func.coalesce(
                    Transaction.fulfilled_subscription_id,
                    SubscriptionPurchaseIdempotency.subscription_id,
                ),
            )
            .outerjoin(
                Transaction,
                Transaction.idempotency_key == PlategaMandate.first_charge_id.cast(String),
            )
            .outerjoin(
                SubscriptionPurchaseIdempotency,
                SubscriptionPurchaseIdempotency.key == Transaction.idempotency_key,
            )
            .where(
                PlategaMandate.user_id == actor_id,
                PlategaMandate.status.in_(OPEN),
            )
            .order_by(PlategaMandate.created_at)
        )
        return [public_state(row, fulfilled_id) for row, fulfilled_id in rows]

    async def assert_available(self, target: int) -> None:
        open_id = await self.session.scalar(
            select(PlategaMandate.id)
            .outerjoin(
                Transaction,
                Transaction.idempotency_key == PlategaMandate.first_charge_id.cast(String),
            )
            .outerjoin(
                SubscriptionPurchaseIdempotency,
                SubscriptionPurchaseIdempotency.key == Transaction.idempotency_key,
            )
            .where(
                (PlategaMandate.subscription_id == target)
                | (Transaction.fulfilled_subscription_id == target)
                | (SubscriptionPurchaseIdempotency.subscription_id == target),
                PlategaMandate.status.in_(OPEN),
            )
        )
        yookassa = await self.session.scalar(
            select(RecurringPayment.subscription_id).where(
                RecurringPayment.subscription_id == target,
                RecurringPayment.enabled.is_(True)
                | RecurringPayment.pending_transaction_id.is_not(None),
            )
        )
        if open_id is not None or yookassa is not None:
            raise HTTPException(409, "Stop the existing automatic renewal first")

    async def offer(
        self,
        actor_id: int,
        target: Optional[int],
        merchant: str,
        snapshot: PlanSnapshot,
        quote: Any,
        language: Locale,
        *,
        purchase_type: PurchaseType = PurchaseType.RENEW,
        previous_plan: Optional[PlanSnapshot] = None,
        plan_code: Optional[str] = None,
        revisions: Sequence[int] = (),
    ) -> dict:
        unit, count = subscription_interval(snapshot.duration_days)
        consent = consent_text(snapshot, quote.final_price, unit, count, language, purchase_type)
        if revisions:
            consent += (
                "\nПодтверждая, вы принимаете условия магазина (/terms)."
                if str(language).lower() == "ru"
                else "\nBy confirming, you accept the shop terms (/terms)."
            )
        terms = {
            "version": 2,
            "purchase_type": purchase_type.value,
            "previous_plan": previous_plan.to_json() if previous_plan else None,
            "plan_code": plan_code,
            "consent_text": consent,
            "legal_revisions": list(revisions),
            "currency": "RUB",
            "price": str(quote.final_price),
            "days": snapshot.duration_days,
            "interval": unit,
            "count": count,
            "base": str(quote.base_price),
            "anchor_base": str(quote.anchor_base_price),
            "anchor_final": str(quote.anchor_final_price),
            "method_markup": str(quote.method_markup_percent),
            "minimum_raise": str(quote.min_amount_raise),
            "snapshot": snapshot.to_json(),
            "plan_discount": quote.plan_discount_percent,
            "discount": quote.discount_percent,
            "discount_source": quote.discount_source.value,
            "markup": quote.markup_percent,
        }
        row = PlategaMandate(
            id=uuid4(),
            user_id=actor_id,
            subscription_id=target,
            merchant_id=merchant,
            status="OFFERED",
            terms=terms,
            created_at=datetime_now(),
        )
        self.session.add(row)
        await self.session.flush()
        return public_state(row)

    async def reserve(
        self,
        key: UUID,
        owner_id: int,
        merchant: str,
        eligibility: PurchaseEligibility,
        pricer: CheckoutPricer,
        *,
        known_squads: Optional[frozenset[UUID]],
    ) -> tuple[PlategaMandate, bool]:
        before = await self.get(key)
        if before.user_id != owner_id:
            raise HTTPException(404, "Platega enrollment not found")
        purchase_type = initial_purchase(before)
        if purchase_type is PurchaseType.NEW:
            await eligibility.lock_user(owner_id)
        elif before.subscription_id is not None:
            # Serialize the two providers on the same subscription row.
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(17452814, :target)"),
                {"target": before.subscription_id},
            )
        row = await self.get(key, lock=True)
        if row.merchant_id != merchant:
            raise HTTPException(409, "Platega merchant has changed")
        if row.status != "OFFERED":
            return row, False
        if row.created_at < datetime_now() - OFFER_LIFETIME:
            raise HTTPException(409, "Quote expired")
        plan_id = row.terms["snapshot"]["plan_id"]
        if purchase_type is PurchaseType.NEW:
            pending = await eligibility.open_new_orders(owner_id)
            await eligibility.assert_below_cap(owner_id, lock=True, pending=pending)
        else:
            if row.subscription_id is None:
                raise HTTPException(409, "Subscription was removed")
            previous = row.terms.get("previous_plan")
            await checkout_target(
                SubscriptionRepository(self.session),
                row.subscription_id,
                owner_id,
                previous["plan_id"] if previous else plan_id,
                purchase_type,
            )
            await self.assert_available(row.subscription_id)
        plan, user = await pricer.load_purchasable_plan(
            owner_id,
            plan_id,
            row.terms.get("plan_code"),
            row.subscription_id if purchase_type is PurchaseType.RENEW else None,
            known_squads=known_squads,
        )
        if (
            plan.is_trial
            or not plan.allow_renewal
            or not any(
                d.days == row.terms["days"] and not d.is_free for d in plan.sellable_durations()
            )
            or (
                purchase_type is not PurchaseType.RENEW
                and not await eligibility.is_purchasable(
                    plan,
                    user,
                    known_squads=known_squads,
                    has_open_order=await eligibility.open_new_orders(owner_id) > 0,
                )
            )
        ):
            raise HTTPException(409, "The plan no longer offers this checkout")
        row.accepted_at = datetime_now()
        row.status = "CREATING"
        return row, True

    async def accept(
        self,
        key: UUID,
        actor: UserDto,
        merchant: str,
        provider: PlategaSubscriptions,
        eligibility: PurchaseEligibility,
        pricer: CheckoutPricer,
        legal: LegalRepository,
        revisions: Sequence[int],
    ) -> dict:
        known_squads = await pricer.known_squads()
        async with self.uow:
            row, should_create = await self.reserve(
                key, actor.id, merchant, eligibility, pricer, known_squads=known_squads
            )
            if not should_create:
                return public_state(row)
            terms = row.terms
            saved_revisions = terms.get("legal_revisions")
            if saved_revisions is not None:
                if saved_revisions != revisions:
                    raise HTTPException(409, "Shop terms changed. Open a new offer")
                await legal.add_acceptances(
                    [
                        CreateLegalAcceptanceDto(
                            user_id=actor.id,
                            revision_id=revision_id,
                            channel=PurchaseChannel.BOT,
                            trigger=LegalAcceptanceTrigger.PAYMENT,
                            transaction_id=None,
                            ip_address=None,
                        )
                        for revision_id in saved_revisions
                    ]
                )
        try:
            intent = await provider.create(
                price=Decimal(terms["price"]),
                days=terms["days"],
                description=f"Renewal {terms['days']}d / {key}",
                user_id=actor.id,
                telegram_id=actor.telegram_id,
                email=actor.email,
            )
        except (HTTPError, PaymentGatewayError, ValueError, KeyError) as error:
            async with self.uow:
                row = await self.get(key, lock=True)
                if row.provider_id is None and row.status == "CREATING":
                    row.status = "UNKNOWN"
            raise HTTPException(
                502, "Check the enrollment with the merchant before retrying"
            ) from error
        async with self.uow:
            row = await self.get(key, lock=True)
            provider_id = UUID(intent.provider_payment_id)
            if row.provider_id == provider_id:
                return public_state(row)
            if row.provider_id or row.status != "CREATING":
                raise HTTPException(409, "The enrollment changed")
            row.provider_id = provider_id
            row.checkout_url = intent.confirmation_url
            row.status = "PENDING"
            return public_state(row)

    async def recover(
        self, key: UUID, provider_id: UUID, merchant: str, provider: PlategaSubscriptions
    ) -> dict:
        async with self.uow:
            row = await self.get(key)
            if row.merchant_id != merchant or not row.accepted_at:
                raise HTTPException(409, "The enrollment has no matching consent or merchant")
            if row.provider_id == provider_id:
                return public_state(row)
            if row.provider_id or row.status not in {"UNKNOWN", "CREATING"}:
                raise HTTPException(409, "This enrollment cannot be recovered")
            terms = row.terms
        receipt = await provider.read(provider_id)
        if (
            receipt.description != f"Renewal {terms['days']}d / {key}"
            or receipt.amount != Decimal(terms["price"])
            or receipt.currency != "RUB"
            or receipt.count != terms["count"]
            or INTERVALS.get(receipt.unit.lower()) != terms["interval"]
            or STATUS_MAP.get(receipt.status.replace("_", "").lower()) is None
        ):
            raise HTTPException(409, "Provider subscription does not match the recorded offer")
        async with self.uow:
            row = await self.get(key, lock=True)
            if row.provider_id == provider_id:
                return public_state(row)
            if row.provider_id or row.status not in {"UNKNOWN", "CREATING"}:
                raise HTTPException(409, "The enrollment changed")
            row.provider_id = provider_id
            update_status(row, receipt)
            return public_state(row)

    async def cancel(
        self, key: UUID, owner_id: int, merchant: str, provider: PlategaSubscriptions
    ) -> dict:
        async with self.uow:
            row = await self.get(key, lock=True)
            if row.user_id != owner_id:
                raise HTTPException(404, "Platega enrollment not found")
            if row.status == "CANCELED":
                return public_state(row)
            if row.merchant_id != merchant or row.provider_id is None:
                raise HTTPException(409, "Check the enrollment with the merchant")
            pid = row.provider_id
            row.status = "CANCELING"
        # This provider operation is idempotent and can be retried if the response is lost.
        await provider.cancel(pid)
        async with self.uow:
            row = await self.get(key, lock=True)
            mark_cancelled(row)
            return public_state(row)


def mark_cancelled(row: PlategaMandate) -> None:
    row.status = "CANCELED"
    row.cancelled_at = row.cancelled_at or datetime_now()
    row.checkout_url = None
    row.next_charge_at = None


def update_status(row: PlategaMandate, receipt: SubscriptionReceipt) -> None:
    # A payment/activation may reach the webhook after the customer pressed cancel.
    if row.status in {"CANCELING", "CANCELED"}:
        if receipt.status.lower() in {"cancelled", "canceled"}:
            mark_cancelled(row)
        return
    status = STATUS_MAP.get(receipt.status.replace("_", "").lower())
    if status == "CANCELED":
        mark_cancelled(row)
    elif status:
        row.status = status
        row.next_charge_at = receipt.next_charge_at
        if status != "PENDING":
            row.checkout_url = None


def order_dto(
    row: PlategaMandate,
    payment_id: UUID,
    plan_id: Optional[int],
    purchase_type: PurchaseType,
    target: Optional[int],
) -> CreateTransactionDto:
    terms = row.terms
    if row.user_id is None:
        raise PaymentGatewayError("Mandate owner is unavailable")
    snapshot = PlanSnapshot.from_json(terms["snapshot"])
    return CreateTransactionDto(
        user_id=row.user_id,
        plan_id=plan_id,
        plan_snapshot=snapshot,
        duration_days=terms["days"],
        currency=Currency.RUB,
        purchase_type=purchase_type,
        channel=PurchaseChannel.BOT,
        target_subscription_id=target,
        previous_plan_snapshot=PlanSnapshot.from_json(terms["previous_plan"])
        if purchase_type is PurchaseType.CHANGE
        else None,
        gateway_type=GATEWAY,
        gateway_account=row.merchant_id,
        base_price=Decimal(terms["base"]),
        discount_percent=terms["discount"],
        discount_source=DiscountSource(terms["discount_source"]),
        plan_discount_percent=terms["plan_discount"],
        markup_percent=terms["markup"],
        method_markup_percent=Decimal(terms["method_markup"]),
        min_amount_raise=Decimal(terms["minimum_raise"]),
        final_price=Decimal(terms["price"]),
        anchor_base_price=Decimal(terms["anchor_base"]),
        anchor_final_price=Decimal(terms["anchor_final"]),
        customer_email=None,
        idempotency_key=str(payment_id),
        expires_at=datetime_now(),
        is_recurring=True,
    )


async def find_charge_order(
    row: PlategaMandate, key: str, transactions: TransactionRepository
) -> Optional[TransactionDto]:
    order = await transactions.find_by_external_payment_id(key, gateway_type=GATEWAY)
    if order is not None and (
        not order.is_recurring
        or order.idempotency_key != key
        or order.user_id != row.user_id
        or order.gateway_account != row.merchant_id
    ):
        raise PaymentGatewayError("Platega payment is already linked to another order")
    return order


async def bind_charge(uow: UnitOfWork, row: PlategaMandate, payment_id: UUID) -> None:
    await uow.session.execute(
        insert(PlategaCharge)
        .values(payment_id=payment_id, mandate_id=row.id)
        .on_conflict_do_nothing(index_elements=[PlategaCharge.payment_id])
    )
    holder = await uow.session.scalar(
        select(PlategaCharge.mandate_id).where(PlategaCharge.payment_id == payment_id)
    )
    if holder != row.id:
        raise PaymentGatewayError("Platega charge belongs to another mandate")


async def new_charge_order(
    row: PlategaMandate,
    payment_id: UUID,
    status: str,
    uow: UnitOfWork,
    transactions: TransactionRepository,
) -> Optional[TransactionDto]:
    purchase_type = initial_purchase(row)
    target = row.subscription_id
    if purchase_type is not PurchaseType.RENEW and row.first_charge_id is None:
        # A failed bank attempt must leave the opening purchase available.
        if status == "CANCELED":
            return None
        row.first_charge_id = payment_id
    elif row.first_charge_id is not None:
        initial = await transactions.find_by_idempotency_key(
            str(row.first_charge_id), gateway_type=GATEWAY
        )
        target = None
        if initial:
            target = initial.fulfilled_subscription_id or await uow.session.scalar(
                select(SubscriptionPurchaseIdempotency.subscription_id).where(
                    SubscriptionPurchaseIdempotency.key == initial.idempotency_key
                )
            )
            if target is None and not initial.fulfillment_hold:
                # Preserve the order of application when the bank sends a second charge early.
                raise HTTPException(503, "The initial Platega order has not been fulfilled")
        purchase_type = PurchaseType.RENEW
    plan_id = await uow.session.scalar(
        select(Plan.id).where(Plan.id == row.terms["snapshot"]["plan_id"])
    )
    return await transactions.create(order_dto(row, payment_id, plan_id, purchase_type, target))


async def record_charge(
    row: PlategaMandate,
    payment_id: UUID,
    status: str,
    uow: UnitOfWork,
    transactions: TransactionRepository,
    dispatch: PurchaseSubscriptionDispatch,
) -> bool:
    await bind_charge(uow, row, payment_id)
    key = str(payment_id)
    order = await find_charge_order(row, key, transactions)
    if status == "CHARGEBACKED":
        if order is not None:
            await transactions.mark_status_if(
                order.id,
                TransactionStatus.REFUNDED,
                current=frozenset({TransactionStatus.PAID}),
            )
        return True
    if row.user_id is None:
        return True
    if order is None:
        order = await new_charge_order(row, payment_id, status, uow, transactions)
        if order is None:
            return False
    if status == "CANCELED":
        await transactions.mark_status_if(
            order.id,
            TransactionStatus.CANCELED,
            current=frozenset({TransactionStatus.PENDING}),
            external_payment_id=key,
        )
        return False
    if not await transactions.mark_status_if(
        order.id,
        TransactionStatus.PAID,
        current=CAN_SETTLE,
        external_payment_id=key,
    ):
        return order.fulfillment_hold is FulfillmentHold.PLAN_CHANGED
    if await charge_can_be_fulfilled(order, SubscriptionRepository(uow.session)):
        await uow.after_commit(partial(dispatch_fulfillment, dispatch, order))
        return False
    await transactions.set_fulfillment_hold(order.id, FulfillmentHold.PLAN_CHANGED)
    return True


async def charge_can_be_fulfilled(
    order: TransactionDto, subscriptions: SubscriptionRepository
) -> bool:
    if order.purchase_type is PurchaseType.NEW:
        return True
    if order.target_subscription_id is None:
        return False
    is_change = order.purchase_type is PurchaseType.CHANGE
    expected_plan = order.plan_snapshot.plan_id
    if is_change:
        if order.previous_plan_snapshot is None:
            return False
        expected_plan = order.previous_plan_snapshot.plan_id
    try:
        sub = await subscriptions.get_by_id(order.target_subscription_id)
    except NotFoundError:
        return False
    return owned(sub, order.user_id, expected_plan, allow_unlimited=is_change)

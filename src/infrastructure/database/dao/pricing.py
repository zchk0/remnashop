from datetime import datetime, timedelta
from decimal import Decimal

from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import ColumnElement, Numeric, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Remnawave
from src.application.common.dao import PlanDao, SettingsDao, SubscriptionDao, UserDao
from src.application.dto import PlanDto, SubscriptionDto, UserDto
from src.application.dto.price_book import PriceBook, Sale
from src.application.services.price_book import (
    QuoteContext,
    Segment,
    convert,
    paid_since,
    project_plan,
    remaining,
)
from src.core.constants import DEFAULT_PAYMENT_TIMEOUT_MINUTES
from src.core.enums import Currency, PurchaseType, TransactionStatus
from src.core.exceptions import CheckoutPriceChangedError
from src.core.utils.panel_identity import subscription_ref
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import Transaction as Order

from .transaction import RECEIVED_PAYMENT


def pending(now: datetime) -> ColumnElement[bool]:
    return and_(
        Order.status == TransactionStatus.PENDING,
        Order.created_at > now - timedelta(minutes=DEFAULT_PAYMENT_TIMEOUT_MINUTES),
    )


async def sale_uses(
    session: AsyncSession, user_id: int, plan_id: int, sale: Sale, now: datetime
) -> int:
    query = select(func.count(Order.id)).where(
        Order.user_id == user_id,
        Order.is_test.is_(False),
        Order.plan_snapshot["id"].as_integer() == plan_id,
        Order.pricing["plan_discount_percent"].as_integer() > 0,
        or_(RECEIVED_PAYMENT, pending(now)),
    )
    if sale.starts:
        query = query.where(Order.created_at >= sale.starts)
    return await session.scalar(query) or 0


async def loyalty_discount(
    session: AsyncSession, book: PriceBook, user_id: int, now: datetime
) -> int:
    if not book.tiers or user_id in book.excluded:
        return 0
    since = paid_since(book, now)
    amount = Order.pricing["final_amount"].as_string().cast(Numeric)
    query = (
        select(Order.currency, func.sum(amount))
        .where(
            RECEIVED_PAYMENT,
            Order.user_id == user_id,
            Order.is_test.is_(False),
            Order.paid_at.is_not(None),
            amount > 0,
        )
        .group_by(Order.currency)
    )
    if since:
        query = query.where(Order.paid_at >= since)
    total = Decimal(0)
    for currency, value in (await session.execute(query)).tuples():
        total += convert(book, value, currency, book.anchor)
    return max((percent for threshold, percent in book.tiers if total >= threshold), default=0)


async def paid_segments(session: AsyncSession, sub: SubscriptionDto) -> list[Segment]:
    # Only linked terms have unambiguous ownership and an actual calendar duration.
    query = select(Order.term_started_at, Order.added_days, Order.pricing, Order.currency).where(
        Order.user_id == sub.user_id,
        Order.issued_subscription_id == sub.id,
        Order.is_test.is_(False),
        RECEIVED_PAYMENT,
        Order.paid_at.is_not(None),
        Order.term_started_at.is_not(None),
        Order.added_days.is_not(None),
    )
    segments = []
    for start, days, pricing, currency in (await session.execute(query)).tuples():
        if start is None or days is None:
            continue
        paid = Decimal(str(pricing.get("plan_amount") or pricing["final_amount"]))
        if paid > 0:
            segments.append(Segment(start, days, paid, currency))
    return segments


class ShopPricing:
    def __init__(
        self,
        session: AsyncSession,
        settings: SettingsDao,
        plans: PlanDao,
        users: UserDao,
        subscriptions: SubscriptionDao,
        panel: Remnawave,
    ) -> None:
        self.session = session
        self.settings = settings
        self.plans = plans
        self.users = users
        self.subscriptions = subscriptions
        self.panel = panel

    async def lock(self, user_id: int, plan_id: int) -> tuple[UserDto, PlanDto]:
        await self.users.lock_for_update(user_id)
        user = await self.users.get_by_id(user_id)
        plan = await self.plans.get_by_id(plan_id)
        if not user or not plan:
            raise CheckoutPriceChangedError("Order is no longer available")
        return user, plan

    async def load(self, user: UserDto, plan: PlanDto, kind: PurchaseType) -> QuoteContext:
        book = (await self.settings.get_fresh()).extra.price_book
        now = datetime_now()
        sale = book.sales.get(str(plan.id))
        used = 0
        if sale and sale.limit and sale.active(now):
            used = await sale_uses(self.session, user.id, plan.id, sale, now)
        loyalty = await loyalty_discount(self.session, book, user.id, now)
        old = None
        amounts: dict[Currency, Decimal] = {}
        if kind == PurchaseType.CHANGE and book.credit and not plan.is_trial:
            old = await self.subscriptions.get_current(user.id)
            if old and not old.is_trial and old.plan_snapshot.id != plan.id:
                amounts = await self._credit(book, old, now)
        return QuoteContext(
            book,
            project_plan(book, plan),
            sale.active(now, used) if sale else 0,
            loyalty,
            book.markups.get(str(user.id), 0),
            old,
            amounts,
        )

    async def _credit(
        self, book: PriceBook, old: SubscriptionDto, now: datetime
    ) -> dict[Currency, Decimal]:
        if old.expire_at <= now or old.grace_until:
            return {}
        reserved = await self.session.scalar(
            select(Order.id)
            .where(
                Order.user_id == old.user_id,
                Order.is_test.is_(False),
                Order.pricing["credit_from"].as_integer() == old.id,
                or_(pending(now), Order.status == TransactionStatus.COMPLETED),
            )
            .limit(1)
        )
        if reserved:
            return {}
        segments = await paid_segments(self.session, old)
        traffic_left = None
        if (
            segments
            and book.traffic_cap
            and not old.is_unlimited
            and old.traffic_limit > 0
            and old.traffic_limit_strategy == TrafficLimitStrategy.NO_RESET
        ):
            remote = await self.panel.get_user_by_uuid(subscription_ref(old))
            if not remote:
                raise CheckoutPriceChangedError("Traffic usage unavailable")
            limit = old.traffic_limit * 1024**3
            traffic_left = max(
                Decimal(0), 1 - Decimal(int(remote.user_traffic.used_traffic_bytes)) / limit
            )
        return remaining(segments, old, now, traffic_left)

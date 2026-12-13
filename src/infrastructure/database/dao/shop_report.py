from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from typing import Any

from sqlalchemy import Numeric, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import (
    Currency,
    PromocodeActivationEventStatus,
    PurchaseType,
    Role,
    SubscriptionStatus,
    TransactionStatus,
)
from src.core.utils.panel_identity import PanelUserRef, subscription_ref
from src.infrastructure.database.models import (
    OutboxEntry,
    PromocodeActivation,
    Referral,
    Subscription,
    Transaction,
    User,
)

from .transaction import RECEIVED_AT, RECEIVED_PAYMENT, paid_subscription_query


def _money(amounts: dict[Currency, Decimal]) -> str:
    return (
        " · ".join(f"{amount:.2f} {currency.value}" for currency, amount in sorted(amounts.items()))
        or "0"
    )


async def report_data(
    session: AsyncSession, start: datetime, end: datetime, now: datetime
) -> tuple[dict[str, Any], set[PanelUserRef]]:
    registrations = await session.scalar(
        select(func.count(User.id)).where(
            User.role == Role.USER, User.created_at >= start, User.created_at < end
        )
    )
    trials = await session.scalar(
        select(func.count(Subscription.id)).where(
            Subscription.is_trial, Subscription.created_at >= start, Subscription.created_at < end
        )
    )
    amount = Transaction.pricing["final_amount"].as_string().cast(Numeric)
    received = and_(RECEIVED_PAYMENT, Transaction.is_test.is_(False), amount > 0)
    payments = await session.execute(
        select(Transaction.purchase_type, Transaction.currency, func.count(), func.sum(amount))
        .where(received, RECEIVED_AT >= start, RECEIVED_AT < end)
        .group_by(Transaction.purchase_type, Transaction.currency)
    )
    counts: dict[PurchaseType, int] = defaultdict(int)
    amounts: dict[PurchaseType, dict[Currency, Decimal]] = defaultdict(dict)
    revenue: dict[Currency, Decimal] = defaultdict(Decimal)
    for kind, currency, count, total in payments:
        counts[kind] += count
        amounts[kind][currency] = total
        revenue[currency] += total

    first = (
        select(Transaction.user_id, func.min(RECEIVED_AT).label("paid"))
        .where(received, RECEIVED_AT < end)
        .group_by(Transaction.user_id)
        .subquery()
    )
    had_trial = (
        select(Subscription.id)
        .where(
            Subscription.user_id == first.c.user_id,
            Subscription.is_trial,
            Subscription.created_at <= first.c.paid,
        )
        .exists()
    )
    payers, converted = (
        await session.execute(
            select(func.count(), func.count().filter(had_trial))
            .select_from(first)
            .where(first.c.paid >= start)
        )
    ).one()

    active = await session.execute(
        select(Subscription.is_trial, Subscription.user_remna_id, Subscription.panel_user_id)
        .join(User, User.id == Subscription.user_id)
        .where(
            (User.current_subscription_id == Subscription.id)
            | Subscription.plan_snapshot["additional"].as_boolean().is_(True)
        )
        .where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expire_at > now,
            Subscription.is_trial
            | paid_subscription_query(
                Subscription.user_id,
                Subscription.id,
                Subscription.plan_snapshot["id"].as_integer(),
                Subscription.created_at,
            ).scalar_subquery(),
        )
    )
    active_trials = active_paid = 0
    refs: set[PanelUserRef] = set()
    for row in active:
        if row.is_trial:
            active_trials += 1
        else:
            active_paid += 1
            if row.user_remna_id or row.panel_user_id:
                refs.add(subscription_ref(row))

    top = await session.execute(
        select(User.id, User.name, func.count(Referral.id))
        .join(Referral, Referral.referrer_id == User.id)
        .where(
            Referral.detached_at.is_(None),
            Referral.created_at >= start,
            Referral.created_at < end,
        )
        .group_by(User.id, User.name)
        .order_by(func.count(Referral.id).desc(), User.id)
        .limit(5)
    )
    data: dict[str, Any] = {
        "new_users": registrations,
        "new_trials": trials,
        "payers": payers,
        "converted": converted,
        "revenue": _money(revenue),
        "active_trials": active_trials,
        "active_paid": active_paid,
        "top": "\n".join(
            f"{escape((name or '').strip()[:48]) or 'User #' + str(uid)} — {count}"
            for uid, name, count in top
        )
        or "—",
    }
    for kind in PurchaseType:
        data[kind.value.lower()] = f"{counts[kind]} · {_money(amounts[kind])}"
    return data, refs


def is_surge(recent: int, baseline: int, floor: int) -> bool:
    return recent >= floor and recent * 168 >= baseline * 5


async def service_problems(session: AsyncSession, now: datetime) -> dict[str, int]:
    problems: dict[str, int] = {}
    hour = now - timedelta(hours=1)
    for key, created, condition, floor in (
        ("signup", User.created_at, User.role == Role.USER, 30),
        ("trial", Subscription.created_at, Subscription.is_trial, 20),
    ):
        recent, baseline = (
            await session.execute(
                select(
                    func.count().filter(created >= hour), func.count().filter(created < hour)
                ).where(condition, created >= hour - timedelta(days=7), created < now)
            )
        ).one()
        if is_surge(recent, baseline, floor):
            problems[key] = recent

    failures = await session.execute(
        select(Transaction.gateway_type, func.count())
        .where(
            Transaction.status == TransactionStatus.FAILED,
            Transaction.is_test.is_(False),
            Transaction.updated_at >= hour,
            Transaction.updated_at < now,
        )
        .group_by(Transaction.gateway_type)
        .having(func.count() >= 5)
    )
    for gateway, count in failures:
        problems[f"gateway:{gateway.value}"] = count

    pending = PromocodeActivationEventStatus.PENDING
    failed = PromocodeActivationEventStatus.FAILED
    waiting, exhausted = (
        await session.execute(
            select(
                func.count().filter(
                    and_(
                        PromocodeActivation.event_status == pending,
                        PromocodeActivation.activated_at <= now - timedelta(minutes=5),
                    )
                ),
                func.count().filter(PromocodeActivation.event_status == failed),
            ).where(PromocodeActivation.event_status.in_([pending, failed]))
        )
    ).one()
    delayed, blocked = (
        await session.execute(
            select(
                func.count().filter(
                    and_(
                        OutboxEntry.status.in_(("pending", "running")),
                        OutboxEntry.due_at <= now - timedelta(minutes=5),
                    )
                ),
                func.count().filter(OutboxEntry.status.in_(("failed", "review"))),
            ).where(OutboxEntry.status.in_(("pending", "running", "failed", "review")))
        )
    ).one()
    waiting += delayed
    exhausted += blocked
    if waiting:
        problems["outbox"] = waiting
    if exhausted:
        problems["exhausted"] = exhausted
    return problems

from datetime import datetime, timedelta

from dishka.integrations.taskiq import FromDishka, inject
from loguru import logger
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import (
    SettingsDao,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services.expiry import ExpiryService
from src.core.enums import SubscriptionStatus
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import Subscription, User
from src.infrastructure.taskiq.broker import broker


async def candidates(
    session: AsyncSession, config: ExtraSettingsDto, now: datetime, after: int
) -> list[tuple[int, int]]:
    sub = Subscription
    ended = func.greatest(sub.expire_at, sub.grace_ended_at)
    due = [sub.grace_until <= now]
    active = and_(
        sub.grace_until.is_(None),
        sub.status.in_(
            [SubscriptionStatus.ACTIVE, SubscriptionStatus.LIMITED, SubscriptionStatus.EXPIRED]
        ),
    )
    if config.grace_enabled:
        due.append(
            and_(
                active,
                sub.is_trial.is_(False),
                sub.expire_at > now - timedelta(days=1),
                or_(sub.grace_ended_at.is_(None), sub.expire_at > sub.grace_ended_at),
            )
        )
    if config.expiry_disable_enabled:
        cutoff = now - timedelta(days=config.expiry_disable_after_days)
        due.append(
            and_(
                active,
                or_(sub.expiry_disable_handled_at.is_(None), sub.expiry_disable_handled_at < ended),
                or_(
                    ended <= cutoff,
                    and_(
                        ended <= cutoff + timedelta(days=config.expiry_disable_warn_days),
                        or_(
                            sub.expiry_disable_warned_at.is_(None),
                            sub.expiry_disable_warned_at < ended,
                        ),
                    ),
                ),
            )
        )
    stmt = (
        select(sub.user_id, sub.id)
        .join(User, User.id == sub.user_id)
        .where(
            sub.id > after,
            sub.expire_at <= now,
            sub.status != SubscriptionStatus.DELETED,
            (User.current_subscription_id == sub.id)
            | sub.plan_snapshot["additional"].as_boolean().is_(True),
            or_(*due),
        )
        .order_by(sub.id)
        .limit(100)
    )
    return list((await session.execute(stmt)).tuples().all())


@broker.task(schedule=[{"cron": "*/5 * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def sweep_expiry(
    settings: FromDishka[SettingsDao],
    session: FromDishka[AsyncSession],
    expiry: FromDishka[ExpiryService],
) -> None:
    config = (await settings.get_fresh()).extra
    now = datetime_now()
    cursor = 0
    while rows := await candidates(session, config, now, cursor):
        for owner, idx in rows:
            cursor = idx
            try:
                await expiry.check(owner, idx)
            except Exception:
                await session.rollback()
                logger.exception(f"Subscription expiry check failed for {idx}")

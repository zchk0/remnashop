from datetime import timedelta

from dishka.integrations.taskiq import FromDishka, inject
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.utils.time import datetime_now
from src.infrastructure.database.models.referral import BonusWithdrawal
from src.infrastructure.services.referral_days import ReferralDays
from src.infrastructure.taskiq.broker import broker


@broker.task(schedule=[{"cron": "*/5 * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def retry_bonus_days(
    session: FromDishka[AsyncSession], days: FromDishka[ReferralDays]
) -> None:
    row = BonusWithdrawal
    pending = await session.execute(
        select(row.user_id, row.request_id).where(
            row.completed_at.is_(None), row.created_at < datetime_now() - timedelta(minutes=1)
        )
    )
    for owner, key in pending.tuples().all():
        await days.resume(owner, key)

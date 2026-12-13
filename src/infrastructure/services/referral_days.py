from datetime import datetime, timedelta
from uuid import UUID

from loguru import logger
from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Remnawave
from src.application.common.dao import ReferralDao, SettingsDao, SubscriptionDao, UserDao
from src.application.dto import SubscriptionDto
from src.application.services.expiry import same_instant
from src.application.services.terms import apply_exact_extension, leave_grace
from src.core.constants import UNLIMITED_EXPIRE_YEAR
from src.core.enums import SubscriptionStatus
from src.core.utils.panel_identity import subscription_ref
from src.core.utils.time import datetime_now
from src.infrastructure.database.models.referral import BonusWithdrawal


def accepts_days(sub: SubscriptionDto, blocked: list[int]) -> bool:
    return not (
        sub.is_trial
        or sub.is_unlimited
        or sub.plan_snapshot.id in blocked
        or sub.status == SubscriptionStatus.DELETED
        or sub.status == SubscriptionStatus.DISABLED
        and not sub.expiry_disabled_at
    )


def matches_access(sub: SubscriptionDto, end: datetime) -> bool:
    return same_instant(end, sub.access_until) or bool(
        sub.grace_ended_at
        and not sub.grace_until
        and sub.expire_at <= sub.grace_ended_at
        and same_instant(end, sub.grace_ended_at)
    )


class ReferralDays:
    def __init__(
        self,
        session: AsyncSession,
        users: UserDao,
        subscriptions: SubscriptionDao,
        referrals: ReferralDao,
        settings: SettingsDao,
        panel: Remnawave,
    ) -> None:
        self.session = session
        self.users = users
        self.subscriptions = subscriptions
        self.referrals = referrals
        self.settings = settings
        self.panel = panel

    async def targets(self, owner: int) -> list[SubscriptionDto]:
        config = (await self.settings.get_fresh()).referral
        current = await self.subscriptions.get_current(owner)
        subs = await self.subscriptions.get_additional(owner)
        if current:
            subs.insert(0, current)
        return [
            s for s in subs if s.user_id == owner and accepts_days(s, config.blocked_bonus_plans)
        ]

    async def _check_panel(self, sub: SubscriptionDto) -> None:
        remote = await self.panel.get_user_by_uuid(subscription_ref(sub))
        if not remote or (
            remote.status == SubscriptionStatus.DISABLED and not sub.expiry_disabled_at
        ):
            raise ValueError("Unavailable profile")
        if not matches_access(sub, remote.expire_at):
            raise ValueError("Synchronize the profile before spending days")
        if (
            sub.traffic_limit
            and sub.traffic_limit_strategy == TrafficLimitStrategy.NO_RESET
            and (int(remote.user_traffic.used_traffic_bytes) >= sub.traffic_limit * 1024**3)
        ):
            raise ValueError("Traffic is exhausted without reset")

    async def redeem(self, owner: int, target: int, days: int, key: UUID) -> bool:
        try:
            await self._reserve(owner, target, days, key)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return await self.resume(owner, key)

    async def _reserve(self, owner: int, target: int, days: int, key: UUID) -> None:
        if not 1 <= days <= 3650:
            raise ValueError("Invalid day count")
        await self.users.lock_for_update(owner)
        prior = await self.session.get(BonusWithdrawal, key, populate_existing=True)
        if prior:
            if (prior.user_id, prior.subscription_id, prior.days) != (owner, target, days):
                raise ValueError("Different withdrawal for this request")
            return
        if await self.session.scalar(
            select(BonusWithdrawal.request_id)
            .where(BonusWithdrawal.user_id == owner, BonusWithdrawal.completed_at.is_(None))
            .limit(1)
        ):
            raise ValueError("Earlier withdrawal is still processing")
        sub = await self.subscriptions.lock_owned(owner, target)
        rules = (await self.settings.get_fresh()).referral
        if not sub or not accepts_days(sub, rules.blocked_bonus_plans):
            raise ValueError("Unavailable target")
        if days > await self.referrals.balance(owner):
            raise ValueError("Insufficient balance")
        await self._check_panel(sub)
        now = datetime_now()
        end = max(sub.expire_at, now) + timedelta(days=days)
        if end.year >= UNLIMITED_EXPIRE_YEAR:
            raise ValueError("Duration exceeds maximum")
        self.session.add(
            BonusWithdrawal(
                request_id=key,
                user_id=owner,
                subscription_id=target,
                days=days,
                previous_expiry=sub.expire_at,
                target_expiry=end,
                created_at=now,
            )
        )

    async def resume(self, owner: int, key: UUID) -> bool:
        try:
            await self.users.lock_for_update(owner)
            row = await self.session.get(BonusWithdrawal, key, populate_existing=True)
            if not row or row.user_id != owner:
                raise ValueError("Missing withdrawal")
            if row.completed_at is None:
                await self._deliver(row)
                row.completed_at = datetime_now()
            await self.session.commit()
            return True
        except Exception:
            await self.session.rollback()
            logger.exception(f"Withdrawal {key} pending for owner {owner}")
            return False

    async def _deliver(self, row: BonusWithdrawal) -> None:
        sub = await self.subscriptions.lock_owned(row.user_id, row.subscription_id)
        if not sub or not accepts_days(sub, []):
            raise ValueError("Target changed during delivery")
        remote = await self.panel.get_user_by_uuid(subscription_ref(sub))
        if not remote or (
            remote.status == SubscriptionStatus.DISABLED and not sub.expiry_disabled_at
        ):
            raise ValueError("Profile unavailable")
        if (
            same_instant(remote.expire_at, row.target_expiry)
            and remote.status != SubscriptionStatus.DISABLED
        ):
            # The previous write succeeded but the response or database commit was lost.
            if not (
                same_instant(sub.expire_at, row.previous_expiry)
                or same_instant(sub.expire_at, row.target_expiry)
            ):
                raise ValueError("Subscription changed during recovery")
            sub.expire_at = row.target_expiry
            sub.term_anchor_day = None
            leave_grace(sub)
        else:
            if not same_instant(sub.expire_at, row.previous_expiry) or not (
                matches_access(sub, remote.expire_at)
                or same_instant(remote.expire_at, row.target_expiry)
            ):
                raise ValueError("Review concurrent subscription change")
            await apply_exact_extension(self.panel, sub, row.target_expiry)
            leave_grace(sub)
        await self.subscriptions.update(sub)

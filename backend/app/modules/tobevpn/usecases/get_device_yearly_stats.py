from datetime import datetime, timezone
from typing import Final, Optional

from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.subscriptions import SubscriptionRepository, panel_users_where
from app.modules.tobevpn.dto import (
    DeviceYearlyStatsDto,
    GetDeviceYearlyStatsDto,
    YearlyRewardDto,
    YearlyStatsDto,
)
from app.modules.tobevpn.exceptions import DevicePanelError, StatsYearOutOfRangeError
from app.modules.tobevpn.panel import panel_read
from app.modules.tobevpn.repository import DeviceSubscriptionRepository
from app.modules.tobevpn.traffic_ranking import LifetimeTrafficRanking
from app.modules.tobevpn.yearly_repository import YearlyStatsRepository
from app.modules.tobevpn.yearly_rewards import (
    CAMPAIGN_YEAR,
    is_campaign_open,
    is_issuing,
    is_rewardable,
    reward_key,
    shown_reward,
)
from app.modules.users import UserDto, UserRepository

_FIRST_YEAR: Final[int] = 2024


class GetDeviceYearlyStatsUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(
        self,
        users: UserRepository,
        yearly_stats: YearlyStatsRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        subscriptions: SubscriptionRepository,
        remnawave_sdk: RemnawaveSDK,
        traffic_ranking: LifetimeTrafficRanking,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._yearly_stats = yearly_stats
        self._device_subscriptions = device_subscriptions
        self._subscriptions = subscriptions
        self._remnawave_sdk = remnawave_sdk
        self._traffic_ranking = traffic_ranking
        self._uow = uow

    async def execute(self, data: GetDeviceYearlyStatsDto) -> Optional[DeviceYearlyStatsDto]:
        now = datetime_now()
        async with self._uow:
            user = await self._users.find_by_telegram_id(data.telegram_id)
            if user is None or user.deleted_at is not None:
                return None
            year = now.year if data.year is None else data.year
            if not _FIRST_YEAR <= year <= now.year:
                raise StatsYearOutOfRangeError(_FIRST_YEAR, now.year)
            start = datetime(year, 1, 1, tzinfo=timezone.utc)
            end = datetime(year + 1, 1, 1, tzinfo=timezone.utc) if year < now.year else now
            stats = await self._yearly_stats.get_stats(user.id, start, end)
            reward = (
                await self._reward(user, stats, now)
                if is_campaign_open(data.year, now) and not user.is_blocked
                else None
            )
        lifetime_bytes, percentile = await self._traffic(data.telegram_id)
        return DeviceYearlyStatsDto(
            period_start=start,
            period_end=end,
            registered_at=user.created_at,
            days_since_registration=(now - user.created_at).days if user.created_at else None,
            stats=stats,
            traffic_lifetime_bytes=lifetime_bytes,
            traffic_percentile=percentile,
            reward=reward,
        )

    async def _reward(
        self, user: UserDto, stats: YearlyStatsDto, now: datetime
    ) -> Optional[YearlyRewardDto]:
        promocode = await self._yearly_stats.find_granted(user.id, CAMPAIGN_YEAR)
        if promocode is None and is_issuing(now) and await self._has_paid_term(user.id, now):
            candidate = await self._yearly_stats.find_promocode(reward_key(user.created_at, stats))
            if candidate is None or shown_reward(candidate, is_claimed=False, now=now) is None:
                return None
            await self._yearly_stats.grant(user.id, CAMPAIGN_YEAR, candidate.id)
            # a parallel request may have granted another tier first
            promocode = await self._yearly_stats.find_granted(user.id, CAMPAIGN_YEAR)
        if promocode is None:
            return None
        is_claimed = await self._yearly_stats.is_applied(user.id, promocode.id)
        return shown_reward(promocode, is_claimed=is_claimed, now=now)

    async def _has_paid_term(self, user_id: int, now: datetime) -> bool:
        current = await self._device_subscriptions.find_current(user_id)
        if current is None:
            return False
        subscription = await self._subscriptions.get_by_id(current.id)
        return is_rewardable(subscription, now) and await self._yearly_stats.is_paid_subscription(
            user_id, subscription.id
        )

    async def _traffic(self, telegram_id: int) -> tuple[Optional[int], Optional[int]]:
        lifetime_bytes: Optional[int] = None
        percentile: Optional[int] = None
        try:
            # one time limit for both: a slow answer leaves less for the ranking
            async with panel_read("lifetime traffic"):
                profiles = await panel_users_where(self._remnawave_sdk, telegram_id=telegram_id)
                if profiles:
                    lifetime_bytes = sum(int(user.lifetime_used_traffic_bytes) for user in profiles)
                    percentile = await self._traffic_ranking.percentile(telegram_id, lifetime_bytes)
        except DevicePanelError:
            # the total may already be known when the ranking runs out of time
            pass
        return lifetime_bytes, percentile

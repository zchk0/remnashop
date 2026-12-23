from datetime import datetime
from typing import Optional

from app.core.enums import PlanType, SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.plans import PlanRepository
from app.modules.subscriptions import SubscriptionDto, SubscriptionRepository
from app.modules.tobevpn.dto import DeviceSubscriptionDto
from app.modules.tobevpn.repository import DeviceSubscriptionRepository
from app.modules.users import UserRepository


def current_status(subscription: SubscriptionDto, now: datetime) -> SubscriptionStatus:
    # the apps keep a grace period connected, so it counts as the term here
    if subscription.status in (SubscriptionStatus.DISABLED, SubscriptionStatus.DELETED):
        return subscription.status
    if now >= (subscription.grace_until or subscription.expire_at):
        return SubscriptionStatus.EXPIRED
    return subscription.status


class DeviceSubscriptions:
    """A subscription as an answer to a change shows it: without what only a screen needs.
    Called inside the caller's transaction."""

    def __init__(
        self,
        users: UserRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        subscriptions: SubscriptionRepository,
        plans: PlanRepository,
    ) -> None:
        self._users = users
        self._device_subscriptions = device_subscriptions
        self._subscriptions = subscriptions
        self._plans = plans

    async def find_current(self, telegram_id: int) -> Optional[DeviceSubscriptionDto]:
        user = await self._users.find_by_telegram_id(telegram_id)
        ref = await self._device_subscriptions.find_current(user.id) if user is not None else None
        if ref is None:
            return None
        return await self.describe(await self._subscriptions.get_by_id(ref.id))

    async def describe(self, subscription: SubscriptionDto) -> DeviceSubscriptionDto:
        plans = await self._plans.list_by_ids([subscription.plan_snapshot.plan_id])
        ref = await self._device_subscriptions.find_current(subscription.user_id)
        return DeviceSubscriptionDto(
            subscription=subscription,
            plan_type=plans[0].type if plans else PlanType.BOTH,
            current_status=current_status(subscription, datetime_now()),
            user_remna_id=(
                ref.user_remna_id if ref is not None and ref.id == subscription.id else None
            ),
            next_traffic_reset_at=None,
            renewal_url=None,
        )

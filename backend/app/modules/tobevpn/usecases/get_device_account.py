from datetime import datetime
from typing import Optional

from app.core.constants import BUY_LINK_START_PREFIX, T_ME
from app.core.db.uow import UnitOfWork
from app.core.enums import PlanType, SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.plans import PlanRepository
from app.modules.settings import SettingsRepository, bot_username
from app.modules.subscriptions import SubscriptionDto, SubscriptionRepository
from app.modules.tobevpn.catalogue import DeviceCatalogue, is_renewal
from app.modules.tobevpn.dto import DeviceAccountDto, DeviceSubscriptionDto
from app.modules.tobevpn.repository import DeviceSubscriptionRepository
from app.modules.tobevpn.traffic_reset import DeviceTrafficReset
from app.modules.users import UserRepository


def _current_status(subscription: SubscriptionDto, now: datetime) -> SubscriptionStatus:
    # the apps keep a grace period connected, so it counts as the term here
    if subscription.status in (SubscriptionStatus.DISABLED, SubscriptionStatus.DELETED):
        return subscription.status
    if now >= (subscription.grace_until or subscription.expire_at):
        return SubscriptionStatus.EXPIRED
    return subscription.status


class GetDeviceAccountUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(
        self,
        users: UserRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        subscriptions: SubscriptionRepository,
        plans: PlanRepository,
        catalogue: DeviceCatalogue,
        traffic_reset: DeviceTrafficReset,
        settings: SettingsRepository,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._device_subscriptions = device_subscriptions
        self._subscriptions = subscriptions
        self._plans = plans
        self._catalogue = catalogue
        self._traffic_reset = traffic_reset
        self._settings = settings
        self._uow = uow

    async def execute(self, telegram_id: int) -> Optional[DeviceAccountDto]:
        async with self._uow:
            user = await self._users.find_by_telegram_id(telegram_id)
            if user is None or user.deleted_at is not None:
                return None
            ref = await self._device_subscriptions.find_current(user.id)
            if ref is None:
                return DeviceAccountDto(
                    name=user.name,
                    username=user.username,
                    is_admin=user.is_privileged,
                    current=None,
                )
            subscription = await self._subscriptions.get_by_id(ref.id)
            snapshot = subscription.plan_snapshot
            plans = await self._plans.list_by_ids([snapshot.plan_id])
            renewable = not subscription.is_unlimited and any(
                is_renewal(snapshot, plan)
                and any(duration.days == snapshot.duration_days for duration in plan.durations)
                for plan in await self._catalogue.available(plans, user)
            )
            settings = await self._settings.get_bot_settings()
        # both may leave the server, so the transaction is closed by now
        username = await bot_username(settings) if renewable else None
        now = datetime_now()
        status = _current_status(subscription, now)
        return DeviceAccountDto(
            name=user.name,
            username=user.username,
            is_admin=user.is_privileged,
            current=DeviceSubscriptionDto(
                subscription=subscription,
                plan_type=plans[0].type if plans else PlanType.BOTH,
                current_status=status,
                user_remna_id=ref.user_remna_id,
                next_traffic_reset_at=await self._traffic_reset.next_at(subscription, status, now),
                renewal_url=(
                    f"{T_ME}{username}?start={BUY_LINK_START_PREFIX}{snapshot.plan_id}_{snapshot.duration_days}"
                    if username
                    else None
                ),
            ),
        )

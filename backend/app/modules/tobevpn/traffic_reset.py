from datetime import datetime, timedelta
from typing import Final, Optional

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.enums import TrafficLimitStrategy
from remnapy.models import UserResponseDto

from app.core.constants import TIMEZONE
from app.core.enums import SubscriptionStatus
from app.modules.subscriptions import SubscriptionDto, next_traffic_reset

# the panel's schedule: the apps count down to the minute, the shop shows a date
_PANEL_DELAY: Final[dict[TrafficLimitStrategy, timedelta]] = {
    TrafficLimitStrategy.DAY: timedelta(minutes=5),
    TrafficLimitStrategy.MONTH_ROLLING: timedelta(minutes=10),
    TrafficLimitStrategy.WEEK: timedelta(minutes=15),
    TrafficLimitStrategy.MONTH: timedelta(minutes=20),
}


def next_device_reset(
    strategy: TrafficLimitStrategy,
    created_at: Optional[datetime],
    now: datetime,
    last_reset_at: Optional[datetime] = None,
) -> Optional[datetime]:
    delay = _PANEL_DELAY.get(strategy)
    if delay is None:
        return None
    # a reset the panel has just made isn't the next one, whatever this clock says
    since = max(now, last_reset_at.astimezone(TIMEZONE)) if last_reset_at else now
    since -= delay
    if created_at is not None:
        created_at = created_at.astimezone(TIMEZONE)
        since = max(since, created_at) if strategy is TrafficLimitStrategy.MONTH_ROLLING else since
    reset_at = next_traffic_reset(strategy, created_at, since)
    return reset_at + delay if reset_at is not None else None


def next_panel_reset(user: UserResponseDto, now: datetime) -> Optional[datetime]:
    if not user.traffic_limit_bytes:
        return None
    return next_device_reset(
        user.traffic_limit_strategy, user.created_at, now, user.last_traffic_reset_at
    )


class DeviceTrafficReset:
    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk

    async def next_at(
        self, subscription: SubscriptionDto, status: SubscriptionStatus, now: datetime
    ) -> Optional[datetime]:
        """The panel's own terms, the stored ones while it is silent. Outside a transaction."""
        strategy = subscription.traffic_limit_strategy
        if (
            subscription.traffic_limit <= 0
            or status not in (SubscriptionStatus.ACTIVE, SubscriptionStatus.LIMITED)
            or strategy is TrafficLimitStrategy.NO_RESET
        ):
            return None
        try:
            panel_user = await self._remnawave_sdk.users.get_user_by_id(
                subscription.remnawave_user_id
            )
        except Exception as error:
            logger.warning(
                "Traffic reset lookup failed for subscription '{}': {}", subscription.id, error
            )
            return next_device_reset(strategy, subscription.panel_created_at, now)
        return next_panel_reset(panel_user, now)

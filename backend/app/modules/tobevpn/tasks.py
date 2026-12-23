from typing import Final

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from app.core.broker import broker
from app.core.constants import TTL_1H
from app.core.utils.lock import cron_lock
from app.modules.tobevpn.usecases import (
    PruneDeviceNotificationsUseCase,
    PublishDueNotificationsUseCase,
    SendDevicePushesUseCase,
)

# longer than one run, which stops claiming after 35 seconds
_DELIVERY_LOCK_TTL_S: Final[int] = 120
_PRUNE_LOCK_TTL_S: Final[int] = TTL_1H


@broker.task(schedule=[{"cron": "*/1 * * * *"}])
@inject(patch_module=True)
async def deliver_device_notifications_task(
    publish_use_case: FromDishka[PublishDueNotificationsUseCase],
    send_use_case: FromDishka[SendDevicePushesUseCase],
    redis: FromDishka[Redis],
) -> None:
    async with cron_lock(
        redis, "deliver_device_notifications", ttl_seconds=_DELIVERY_LOCK_TTL_S
    ) as acquired:
        if acquired:
            await publish_use_case.system()
            await send_use_case.system()


@broker.task(schedule=[{"cron": "26 3 * * *"}])
@inject(patch_module=True)
async def prune_device_notifications_task(
    use_case: FromDishka[PruneDeviceNotificationsUseCase], redis: FromDishka[Redis]
) -> None:
    async with cron_lock(
        redis, "prune_device_notifications", ttl_seconds=_PRUNE_LOCK_TTL_S
    ) as acquired:
        if acquired:
            await use_case.system()

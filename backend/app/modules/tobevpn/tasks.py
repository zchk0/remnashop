from typing import Final

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from app.core.broker import broker
from app.core.constants import TTL_1H
from app.core.utils.lock import cron_lock
from app.modules.tobevpn.usecases import (
    PruneDeviceNotificationsUseCase,
    PruneDeviceSignInsUseCase,
    PublishDueNotificationsUseCase,
    ResumePromocodeActivationsUseCase,
    SendDevicePushesUseCase,
)

# longer than one run, which stops claiming after 35 seconds
_DELIVERY_LOCK_TTL_S: Final[int] = 120
_PRUNE_LOCK_TTL_S: Final[int] = TTL_1H
# longer than one run: 45 seconds of claiming, then one attempt of up to a minute
_ACTIVATION_LOCK_TTL_S: Final[int] = 150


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


@broker.task(schedule=[{"cron": "*/1 * * * *"}])
@inject(patch_module=True)
async def resume_promocode_activations_task(
    use_case: FromDishka[ResumePromocodeActivationsUseCase], redis: FromDishka[Redis]
) -> None:
    async with cron_lock(
        redis, "resume_promocode_activations", ttl_seconds=_ACTIVATION_LOCK_TTL_S
    ) as acquired:
        if acquired:
            await use_case.system()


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


@broker.task(schedule=[{"cron": "8 * * * *"}])
@inject(patch_module=True)
async def prune_device_sign_ins_task(
    use_case: FromDishka[PruneDeviceSignInsUseCase], redis: FromDishka[Redis]
) -> None:
    async with cron_lock(redis, "prune_device_sign_ins", ttl_seconds=_PRUNE_LOCK_TTL_S) as acquired:
        if acquired:
            await use_case.system()

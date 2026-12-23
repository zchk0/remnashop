"""Run just the fork jobs used by the private API, never its global scheduler."""

import asyncio
import os
from contextlib import suppress

from dishka import AsyncContainer
from loguru import logger

from src.application.common.dao import PromocodeDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.promocode.commands.activate import ActivatePromocode
from src.core.config import AppConfig
from src.infrastructure.database.dao.tobevpn_notification import ToBeVpnNotificationDao
from src.infrastructure.services.fcm import FcmClient
from src.infrastructure.taskiq.tasks.promocodes import retry_pending_promocode_activations
from src.infrastructure.taskiq.tasks.tobevpn_notification import send_tobevpn_pushes


async def deliver(container: AsyncContainer) -> None:
    async with container() as scope:
        await send_tobevpn_pushes.original_func.__dishka_orig_func__(
            await scope.get(AppConfig),
            await scope.get(ToBeVpnNotificationDao),
            await scope.get(UnitOfWork),
            await scope.get(FcmClient),
        )


async def recover(container: AsyncContainer) -> None:
    async with container() as scope:
        await retry_pending_promocode_activations.original_func.__dishka_orig_func__(
            await scope.get(PromocodeDao),
            await scope.get(UserDao),
            await scope.get(ActivatePromocode),
        )


async def schedule(container: AsyncContainer) -> None:
    # The main worker takes the announcements over; the same variable switches it on.
    jobs = (recover,) if os.getenv("TOBEVPN_PUSH_HANDLER") == "worker" else (deliver, recover)
    while True:
        await asyncio.sleep(60)
        for job in jobs:
            try:
                await job(container)
            except Exception as exc:
                logger.error("Device job {} failed ({})", job.__name__, type(exc).__name__)


async def shutdown(task: asyncio.Task) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

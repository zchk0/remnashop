from typing import Final

from app.core.actor import Actor
from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import NOTIFICATION_LIFETIME
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from app.modules.tobevpn.push_repository import DevicePushRepository

_BATCH: Final[int] = 16


class PublishDueNotificationsUseCase(UseCase[None, None]):
    """Opens scheduled announcements in the feed and queues their pushes."""

    required_permission = None

    def __init__(
        self,
        notifications: DeviceNotificationRepository,
        pushes: DevicePushRepository,
        config: AppConfig,
        uow: UnitOfWork,
    ) -> None:
        self._notifications = notifications
        self._pushes = pushes
        self._config = config
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> None:
        if not self._config.tobevpn.is_push_handler:
            return
        now = datetime_now()
        async with self._uow:
            for notification in await self._notifications.lock_due(now, limit=_BATCH):
                if not (notification.is_public or notification.guests_only):
                    await self._notifications.add_recipients(notification)
                if notification.queue_push:
                    await self._pushes.enqueue(
                        notification.id,
                        is_public=notification.is_public,
                        guests_only=notification.guests_only,
                        now=now,
                    )
                await self._notifications.mark_published(
                    notification, now, now + NOTIFICATION_LIFETIME
                )

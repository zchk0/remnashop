from typing import Final

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import (
    NOTIFICATION_PREVIEW_LENGTH,
    DeviceNotificationItemDto,
    DeviceSessionDto,
)
from app.modules.tobevpn.notification_reader import NotificationReaders
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository

_FEED_LIMIT: Final[int] = 50


class ListDeviceNotificationsUseCase:
    def __init__(
        self,
        readers: NotificationReaders,
        notifications: DeviceNotificationRepository,
        uow: UnitOfWork,
    ) -> None:
        self._readers = readers
        self._notifications = notifications
        self._uow = uow

    async def execute(self, session: DeviceSessionDto) -> list[DeviceNotificationItemDto]:
        async with self._uow:
            reader = await self._readers.resolve(session)
            return await self._notifications.list_visible(
                reader, preview_length=NOTIFICATION_PREVIEW_LENGTH, limit=_FEED_LIMIT
            )

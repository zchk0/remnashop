from datetime import datetime
from typing import Optional

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import DeviceNotificationRefDto
from app.modules.tobevpn.notification_reader import NotificationReaders
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository


class ReadDeviceNotificationUseCase:
    def __init__(
        self,
        readers: NotificationReaders,
        notifications: DeviceNotificationRepository,
        uow: UnitOfWork,
    ) -> None:
        self._readers = readers
        self._notifications = notifications
        self._uow = uow

    async def execute(self, data: DeviceNotificationRefDto) -> Optional[datetime]:
        async with self._uow:
            reader = await self._readers.resolve(data.session)
            notification = await self._notifications.find_visible(
                data.notification_id, reader, for_read_mark=True
            )
            if notification is None:
                return None
            if notification.read_at is not None:
                return notification.read_at
            return await self._notifications.mark_read(notification.id, reader, datetime_now())

from typing import Optional

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import DeviceNotificationDto, DeviceNotificationRefDto
from app.modules.tobevpn.notification_reader import NotificationReaders
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository


class GetDeviceNotificationUseCase:
    def __init__(
        self,
        readers: NotificationReaders,
        notifications: DeviceNotificationRepository,
        uow: UnitOfWork,
    ) -> None:
        self._readers = readers
        self._notifications = notifications
        self._uow = uow

    async def execute(self, data: DeviceNotificationRefDto) -> Optional[DeviceNotificationDto]:
        async with self._uow:
            reader = await self._readers.resolve(data.session)
            return await self._notifications.find_visible(data.notification_id, reader)

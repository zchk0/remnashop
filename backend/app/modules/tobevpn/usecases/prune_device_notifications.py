from loguru import logger

from app.core.actor import Actor
from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository


class PruneDeviceNotificationsUseCase(UseCase[None, int]):
    required_permission = None

    def __init__(
        self,
        notifications: DeviceNotificationRepository,
        config: AppConfig,
        uow: UnitOfWork,
    ) -> None:
        self._notifications = notifications
        self._config = config
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> int:
        if not self._config.tobevpn.is_push_handler:
            return 0
        async with self._uow:
            pruned = await self._notifications.delete_expired(datetime_now())
        if pruned:
            logger.info(f"Pruned {pruned} expired app notifications")
        return pruned

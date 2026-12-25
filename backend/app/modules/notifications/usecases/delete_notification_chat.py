from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.notifications.dto import NotificationGroup
from app.modules.notifications.events import NotificationSettingsChangedEvent
from app.modules.notifications.repository import NotificationRepository


class DeleteNotificationChatUseCase(UseCase[NotificationGroup, None]):
    required_permission = Permission.NOTIFICATION_SETTINGS_MANAGE

    def __init__(
        self,
        notification_repository: NotificationRepository,
        uow: UnitOfWork,
        event_publisher: EventPublisher,
    ) -> None:
        self._notification_repository = notification_repository
        self._uow = uow
        self._event_publisher = event_publisher

    async def _execute(self, actor: Actor, data: NotificationGroup) -> None:
        async with self._uow:
            if not await self._notification_repository.delete_chat(data):
                raise NotFoundError(
                    f"'{data}' has no chat", code=ErrorCode.NOTIFICATION_CHAT_NOT_FOUND
                )
            await self._event_publisher.publish(
                NotificationSettingsChangedEvent(actor=actor, changed_fields=[f"chat_{data}"])
            )

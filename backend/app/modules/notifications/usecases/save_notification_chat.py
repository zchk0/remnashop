from typing import Optional

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import ValidationError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.notifications.chat_lookup import lookup_chat
from app.modules.notifications.dto import (
    NOTIFICATION_GROUPS,
    NotificationChatDto,
    SaveNotificationChatDto,
    TelegramChatDto,
)
from app.modules.notifications.events import NotificationSettingsChangedEvent
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.sources import BotTokenSource


class SaveNotificationChatUseCase(UseCase[SaveNotificationChatDto, NotificationChatDto]):
    required_permission = Permission.NOTIFICATION_SETTINGS_MANAGE

    def __init__(
        self,
        notification_repository: NotificationRepository,
        bot_token_source: BotTokenSource,
        uow: UnitOfWork,
        event_publisher: EventPublisher,
    ) -> None:
        self._notification_repository = notification_repository
        self._bot_token_source = bot_token_source
        self._uow = uow
        self._event_publisher = event_publisher

    async def _execute(self, actor: Actor, data: SaveNotificationChatDto) -> NotificationChatDto:
        unknown = set(data.disabled_event_types) - NOTIFICATION_GROUPS[data.group]
        if unknown:
            raise ValidationError(
                f"Not in the '{data.group}' group: {', '.join(sorted(unknown))}",
                code=ErrorCode.NOTIFICATION_CHANNELS_INVALID,
            )
        async with self._uow:
            before = await self._notification_repository.find_chat(data.group)
        chat = await self._chat(data, before)
        saved = NotificationChatDto(
            group=data.group,
            chat_id=chat.chat_id,
            chat_title=chat.title[:255],
            topic_id=chat.topic_id,
            also_personal=data.also_personal,
            disabled_event_types=sorted(set(data.disabled_event_types)),
        )
        async with self._uow:
            saved = await self._notification_repository.save_chat(saved)
            await self._event_publisher.publish(
                NotificationSettingsChangedEvent(actor=actor, changed_fields=[f"chat_{data.group}"])
            )
        return saved

    async def _chat(
        self, data: SaveNotificationChatDto, before: Optional[NotificationChatDto]
    ) -> TelegramChatDto:
        # the types and the mode stay editable while Telegram is unreachable
        if (
            before is not None
            and data.chat.strip() == str(before.chat_id)
            and data.topic_id == before.topic_id
        ):
            return TelegramChatDto(
                chat_id=before.chat_id, title=before.chat_title, topic_id=before.topic_id
            )
        token, proxy = await self._bot_token_source.get_bot_token()
        if token is None:
            raise ValidationError(
                "The bot is not configured", code=ErrorCode.NOTIFICATION_CHAT_BOT_NOT_CONFIGURED
            )
        return await lookup_chat(token, proxy, data.chat, data.topic_id)

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, ValidationError
from app.core.security.permissions import Permission
from app.core.telegram_api import BOT_API_ERRORS, bot_client
from app.core.usecase import UseCase
from app.modules.notifications.chat_lookup import chat_error
from app.modules.notifications.dto import NotificationGroup
from app.modules.notifications.render import TEST_EVENT_TYPE, telegram_card
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.sources import BotTokenSource, NotificationRendererFactory
from app.modules.notifications.telegram import TELEGRAM_TIMEOUT_SECONDS


class SendTestToChatUseCase(UseCase[NotificationGroup, None]):
    required_permission = Permission.NOTIFICATION_SETTINGS_MANAGE

    def __init__(
        self,
        notification_repository: NotificationRepository,
        uow: UnitOfWork,
        bot_token_source: BotTokenSource,
        renderer_factory: NotificationRendererFactory,
    ) -> None:
        self._notification_repository = notification_repository
        self._uow = uow
        self._bot_token_source = bot_token_source
        self._renderer_factory = renderer_factory

    async def _execute(self, actor: Actor, data: NotificationGroup) -> None:
        async with self._uow:
            chat = await self._notification_repository.find_chat(data)
        if chat is None:
            raise NotFoundError(f"'{data}' has no chat", code=ErrorCode.NOTIFICATION_CHAT_NOT_FOUND)
        token, proxy = await self._bot_token_source.get_bot_token()
        if token is None:
            raise ValidationError(
                "The bot is not configured", code=ErrorCode.NOTIFICATION_CHAT_BOT_NOT_CONFIGURED
            )
        renderer = await self._renderer_factory.build()
        title, _ = renderer.render(renderer.default_locale, TEST_EVENT_TYPE, {})
        try:
            async with bot_client(token, proxy, timeout=TELEGRAM_TIMEOUT_SECONDS) as bot:
                await bot.call(
                    "sendMessage",
                    chat_id=chat.chat_id,
                    message_thread_id=chat.topic_id,
                    text=telegram_card(title, "", emoji="🔔"),
                    parse_mode="HTML",
                )
        except BOT_API_ERRORS as error:
            raise chat_error(error) from error

import asyncio
import base64
import string
import traceback
from dataclasses import asdict, replace
from typing import Any, Callable, Optional, Sequence, Union

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNotFound,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.formatting import Text
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loguru import logger
from redis.asyncio import Redis

from src.application.common import EventPublisher, Notifier, TranslatorHub
from src.application.common.dao import SettingsDao, UserDao
from src.application.dto import (
    MediaDescriptorDto,
    MessagePayloadDto,
    NotificationTaskDto,
    SettingsDto,
    SystemNotificationRouteDto,
    TempUserDto,
    UserDto,
)
from src.application.events import ErrorEvent, NotificationErrorEvent, SystemEvent
from src.application.events.base import BaseEvent, UserEvent
from src.application.events.system import (
    BlacklistRegistrationAttemptEvent,
    BotUpdateEvent,
    EarningTaskCompletedEvent,
    NodeStatusChangedEvent,
    PromocodeActivatedEvent,
    RemnashopWelcomeEvent,
    SubscriptionRevokedEvent,
    TorrentBlockerReportEvent,
    TrialActivatedEvent,
    UserDevicesUpdatedEvent,
    UserFirstConnectionEvent,
    UserPurchaseEvent,
    UserRegisteredEvent,
)
from src.application.events.user import (
    SubscriptionExpiredAgoEvent,
    SubscriptionExpiredEvent,
    SubscriptionExpiresEvent,
    SubscriptionLimitedEvent,
    TorrentBlockedEvent,
    UserNotConnectedEvent,
)
from src.core.config import AppConfig
from src.core.constants import DATETIME_VIEW_FORMAT, RAW_BUTTON_TEXT_PREFIX
from src.core.enums import Locale, MediaType, Role
from src.core.types import AnyKeyboard, NotificationType
from src.core.utils.time import shop_zone
from src.infrastructure.payment_gateways.diagnostics import find_payment_gateway_timeout
from src.infrastructure.services.admin_telegram import AdminCard, AdminTelegramQueue
from src.infrastructure.services.event_bus import on_event
from src.infrastructure.services.notification_queue import NotificationWorker
from src.telegram.keyboards import (
    get_buy_keyboard,
    get_close_notification_button,
    get_contact_support_keyboard,
    get_remnashop_keyboard,
    get_remnashop_update_keyboard,
    get_renew_keyboard,
    get_user_keyboard,
)
from src.telegram.widgets import extract_tg_emoji


class NotificationService(Notifier):
    def __init__(
        self,
        bot: Bot,
        config: AppConfig,
        translator_hub: TranslatorHub,
        user_dao: UserDao,
        settings_dao: SettingsDao,
        worker: NotificationWorker,
        event_publisher: EventPublisher,
        redis: Redis,
    ) -> None:
        self.bot = bot
        self.admin_queue = AdminTelegramQueue(redis, self._send_admin_card)
        self.config = config
        self.translator_hub = translator_hub
        self.user_dao = user_dao
        self.settings_dao = settings_dao
        self.worker = worker
        self.event_publisher = event_publisher

    async def notify_user(
        self,
        user: Union[TempUserDto, UserDto],
        payload: Optional[MessagePayloadDto] = None,
        i18n_key: Optional[str] = None,
    ) -> Optional[Message]:
        if not payload and i18n_key:
            payload = MessagePayloadDto(i18n_key=i18n_key)

        if not payload:
            raise ValueError(
                f"Failed to notify user '{user.telegram_id}' because no payload or key provided"
            )

        return await self._send_message(user, payload)

    async def notify_admins(
        self,
        payload: MessagePayloadDto,
        roles: list[Role] = [Role.OWNER, Role.DEV, Role.ADMIN],
    ) -> None:
        await self.worker.enqueue(NotificationTaskDto(payload=payload, roles=roles))

    def _resolve_keyboard(self, event: "BaseEvent") -> "Optional[AnyKeyboard]":
        if isinstance(
            event,
            (
                SubscriptionLimitedEvent,
                SubscriptionExpiredEvent,
                SubscriptionExpiredAgoEvent,
                SubscriptionExpiresEvent,
            ),
        ):
            return get_buy_keyboard() if event.is_trial else get_renew_keyboard()
        if isinstance(event, UserNotConnectedEvent):
            return get_contact_support_keyboard(event.support_url)
        if isinstance(event, TorrentBlockedEvent):
            return get_contact_support_keyboard(event.support_url)
        if isinstance(event, TorrentBlockerReportEvent):
            return get_user_keyboard(event.user_id)
        if isinstance(event, RemnashopWelcomeEvent):
            return get_remnashop_keyboard()
        if isinstance(event, BotUpdateEvent):
            return get_remnashop_update_keyboard()
        if isinstance(event, UserRegisteredEvent):
            return get_user_keyboard(event.user_id, event.referrer_user_id)
        if isinstance(event, BlacklistRegistrationAttemptEvent):
            return get_user_keyboard(event.user_id)
        if isinstance(
            event,
            (
                UserFirstConnectionEvent,
                UserDevicesUpdatedEvent,
                UserPurchaseEvent,
                TrialActivatedEvent,
                SubscriptionRevokedEvent,
                PromocodeActivatedEvent,
                EarningTaskCompletedEvent,
            ),
        ):
            return get_user_keyboard(event.user_id)
        return None

    @on_event(RemnashopWelcomeEvent)
    async def on_remnashop_welcome_event(self, event: RemnashopWelcomeEvent) -> None:
        logger.info(f"Received '{event.event_type}' event")
        payload = event.as_payload()
        payload.reply_markup = self._resolve_keyboard(event)
        await self.notify_admins(payload, roles=[Role.OWNER, Role.DEV])

    @on_event(NotificationErrorEvent)
    async def on_notification_error_event(self, event: NotificationErrorEvent) -> None:
        logger.info(f"Received '{event.event_type}' event")
        await self.notify_admins(event.as_payload(), roles=[Role.OWNER, Role.DEV])

    @on_event(UserEvent)
    async def on_user_event(self, event: UserEvent) -> None:
        logger.info(f"Received '{event.event_type}' event")

        settings: SettingsDto = await self.settings_dao.get()
        if not settings.notifications.is_enabled(event.notification_type):
            logger.info(f"Notification for '{event.notification_type}' is disabled, skipping")
            return

        payload = event.as_payload()
        payload.reply_markup = self._resolve_keyboard(event)
        await self.notify_user(event.user, payload)

    @on_event(SystemEvent)
    async def on_system_event(self, event: SystemEvent) -> None:
        logger.info(f"Received '{event.event_type}' event")

        if isinstance(event, NotificationErrorEvent):
            return

        settings: SettingsDto = await self.settings_dao.get()
        if not settings.notifications.is_enabled(event.notification_type):
            logger.info(f"Notification for '{event.notification_type}' is disabled, skipping")
            return

        payload = event.as_payload()
        payload.reply_markup = self._resolve_keyboard(event)
        if isinstance(event, NodeStatusChangedEvent):
            zone = shop_zone(settings.notifications.shop_timezone)
            payload.i18n_kwargs["last_status_change"] = event.occurred_at.astimezone(zone).strftime(
                DATETIME_VIEW_FORMAT + " %Z"
            )
        await self.notify_system(payload, notification_type=event.notification_type)

    async def deliver_system_event(self, event: SystemEvent) -> None:
        """Deliver an outbox event and return only after all sends complete."""
        if isinstance(event, NotificationErrorEvent):
            return

        settings: SettingsDto = await self.settings_dao.get()
        if not settings.notifications.is_enabled(event.notification_type):
            logger.info(f"Notification for '{event.notification_type}' is disabled, skipping")
            return

        payload = event.as_payload()
        payload.reply_markup = self._resolve_keyboard(event)
        route = settings.notifications.resolve_route(event.notification_type)
        if route and route.is_configured:
            await self._send_to_route(payload, route, raise_on_error=True)
            return

        await self._process_task(
            NotificationTaskDto(
                payload=payload,
                roles=[Role.OWNER, Role.DEV, Role.ADMIN],
            ),
            raise_on_error=True,
        )

    @on_event(ErrorEvent)
    async def on_error_event(self, event: ErrorEvent) -> None:
        logger.info(f"Received '{event.event_type}' event")

        error_type = type(event.exception).__name__
        error_message = Text(str(event.exception)[:512])
        payment_timeout = find_payment_gateway_timeout(event.exception)

        traceback_str = "".join(
            traceback.format_exception(
                type(event.exception),
                event.exception,
                event.exception.__traceback__,
            )
        )

        from src.core.logger import log_buffer  # noqa: PLC0415

        log_context = log_buffer.get_context()
        file_content = (
            "=== LOG CONTEXT (last 100 lines) ===\n\n"
            f"{log_context}\n\n"
            "=== EXCEPTION ===\n\n"
            f"{traceback_str}"
        )
        if payment_timeout is not None:
            file_content = (
                f"=== PAYMENT GATEWAY TIMEOUT ===\n\n{payment_timeout.as_text()}\n{file_content}"
            )

        media = MediaDescriptorDto(
            kind="bytes",
            value=base64.b64encode(file_content.encode("utf-8")).decode(),
            filename=f"error_{event.event_id}.txt",
        )

        payload = event.as_payload(media, error_type, error_message)
        if payment_timeout is not None:
            payload = replace(
                payload,
                i18n_key="event-error.payment-timeout",
                i18n_kwargs={**payload.i18n_kwargs, **payment_timeout.as_i18n_kwargs()},
            )

        await self.notify_system(
            payload,
            roles=[Role.OWNER, Role.DEV],
            notification_type=event.notification_type,
        )

    async def notify_system(
        self,
        payload: MessagePayloadDto,
        roles: list[Role] = [Role.OWNER, Role.DEV, Role.ADMIN],
        notification_type: Optional[NotificationType] = None,
    ) -> None:
        route = None
        if notification_type:
            settings: SettingsDto = await self.settings_dao.get()
            route = settings.notifications.resolve_route(notification_type)

        if route and route.is_configured:
            await self._send_to_route(payload, route)
        else:
            await self.notify_admins(payload, roles=roles)

    async def _send_to_route(
        self,
        payload: MessagePayloadDto,
        route: SystemNotificationRouteDto,
        raise_on_error: bool = False,
    ) -> Optional[Message]:
        chat_id = route.chat_id
        thread_id = route.effective_thread_id

        locale = self.config.default_locale
        text = self._get_translated_text(
            locale=locale,
            i18n_key=payload.i18n_key,
            i18n_kwargs=payload.i18n_kwargs,
        )

        reply_markup = (
            self._translate_keyboard_text(payload.reply_markup, locale)
            if payload.reply_markup is not None
            else None
        )

        if chat_id is None:
            raise ValueError("Missing chat ID")
        card = self._admin_card(payload, chat_id, text, reply_markup, thread_id=thread_id)
        try:
            # Campaign posts and the transactional outbox own their retries.
            if raise_on_error:
                return await self._send_admin_card(card)
            return await self.admin_queue.deliver(card)

        except (
            TelegramForbiddenError,
            TelegramBadRequest,
            TelegramNotFound,
            TelegramMigrateToChat,
            TelegramUnauthorizedError,
        ) as e:
            logger.error(f"Failed to send system notification to route {chat_id}:{thread_id}: {e}")
            await self.event_publisher.publish(
                NotificationErrorEvent(
                    chat_id=chat_id,
                    thread_id=thread_id,
                    reason=str(e),
                )
            )
            if raise_on_error:
                raise

        return None

    def _admin_card(
        self,
        payload: MessagePayloadDto,
        chat_id: int,
        text: str,
        markup: AnyKeyboard | None,
        *,
        thread_id: int | None = None,
        personal: bool = False,
    ) -> AdminCard:
        preview = self._get_link_preview_options(payload)
        return AdminCard(
            chat_id=chat_id,
            thread_id=thread_id,
            text=text,
            markup=markup,
            silent=payload.disable_notification,
            media=payload.media,
            media_type=payload.media_type,
            effect=payload.message_effect if personal else None,
            preview_disabled=preview.is_disabled is True,
            preview_url=preview.url,
            delete_after=payload.delete_after if personal else None,
        )

    async def _send_admin_card(self, card: AdminCard) -> Message | None:
        kwargs: dict[str, Any] = {
            "message_thread_id": card.thread_id,
            "disable_notification": card.silent,
            "reply_markup": card.markup,
        }
        if card.effect:
            kwargs["message_effect_id"] = card.effect
        message: Message
        if card.media_type and card.media:
            method = self._get_media_method(card.media_type)
            if not method:
                raise ValueError("Unsupported admin notification media")
            message = await method(
                card.chat_id, self._build_media(card.media), caption=card.text, **kwargs
            )
        else:
            message = await self.bot.send_message(
                chat_id=card.chat_id,
                text=card.text,
                link_preview_options=LinkPreviewOptions(
                    is_disabled=card.preview_disabled, url=card.preview_url
                ),
                **kwargs,
            )
        if message and card.delete_after:
            asyncio.create_task(
                self._schedule_message_deletion(card.chat_id, message.message_id, card.delete_after)
            )
        return message

    async def notify_channel(self, chat_id: int, payload: MessagePayloadDto) -> Optional[Message]:
        return await self._send_to_route(
            payload, SystemNotificationRouteDto(chat_id=chat_id), raise_on_error=True
        )

    async def delete_notification(self, chat_id: int, message_id: int) -> None:
        try:
            await self.bot.delete_message(chat_id=chat_id, message_id=message_id)
            logger.debug(f"Notification '{message_id}' for chat '{chat_id}' deleted")
        except Exception as e:
            logger.error(f"Failed to delete notification '{message_id}': {e}")
            await self._clear_reply_markup(chat_id, message_id)

    async def _process_task(
        self,
        task: NotificationTaskDto,
        raise_on_error: bool = False,
    ) -> None:
        users = await self.user_dao.filter_by_role(task.roles)

        if not users:
            temp_owner = [TempUserDto.as_temp_owner(telegram_id=self.config.bot.owner_id)]

        await self._broadcast(
            users or temp_owner,
            task.payload,
            raise_on_error=raise_on_error,
        )

    async def _broadcast(
        self,
        users: Sequence[Union[TempUserDto, UserDto]],
        payload: MessagePayloadDto,
        raise_on_error: bool = False,
    ) -> None:
        logger.debug(f"Starting broadcast to '{len(users)}' users")

        results = await asyncio.gather(
            *(self._send_message(user, payload, admin=not raise_on_error) for user in users),
            return_exceptions=True,
        )

        errors: list[Exception] = []
        for user, result in zip(users, results):
            if isinstance(result, Exception):
                errors.append(result)
                logger.error(f"Broadcast failed for user {user.log}: {result}")

        if raise_on_error and errors:
            raise ExceptionGroup("System notification delivery failed", errors)

    async def _send_message(
        self,
        user: Union[TempUserDto, UserDto],
        payload: MessagePayloadDto,
        *,
        admin: bool = False,
    ) -> Optional[Message]:
        if user.telegram_id is None:
            logger.debug(f"Skipping notification for web-only user {user.log}")
            return None

        render_kwargs = payload.i18n_kwargs.copy()

        if isinstance(user, UserDto) and payload.i18n_key == "raw-message":
            user_data = asdict(user)
            render_kwargs = {**user_data, **payload.i18n_kwargs}

        reply_markup = self._prepare_reply_markup(
            payload.reply_markup,
            payload.disable_default_markup,
            payload.delete_after,
            user.language,
            user.telegram_id,
        )

        text = self._get_translated_text(
            locale=user.language,
            i18n_key=payload.i18n_key,
            i18n_kwargs=render_kwargs,
        )

        kwargs: dict[str, Any] = {
            "disable_notification": payload.disable_notification,
            "message_effect_id": payload.message_effect,
            "reply_markup": reply_markup,
        }

        try:
            if admin:
                return await self.admin_queue.deliver(
                    self._admin_card(
                        payload,
                        user.telegram_id,
                        text,
                        reply_markup,
                        personal=True,
                    )
                )
            if payload.is_text:
                message = await self.bot.send_message(
                    chat_id=user.telegram_id,
                    text=text,
                    link_preview_options=self._get_link_preview_options(payload),
                    **kwargs,
                )
            elif payload.media:
                method = self._get_media_method(payload.media_type)
                media = self._build_media(payload.media)

                if not method:
                    logger.warning(f"Unknown media type for payload '{payload}'")
                    return None

                message = await method(user.telegram_id, media, caption=text, **kwargs)
            else:
                logger.error(f"Payload must contain text or media for user {user.log}")
                return None

            if message and payload.delete_after:
                asyncio.create_task(
                    self._schedule_message_deletion(
                        chat_id=user.telegram_id,
                        message_id=message.message_id,
                        delay=payload.delete_after,
                    )
                )

            return message

        except TelegramForbiddenError:
            logger.warning(f"Bot was blocked by user {user.log}")
            return None
        except Exception as e:
            logger.exception(f"Failed to send notification to {user.log}: {e}")
            raise

    @staticmethod
    def _get_link_preview_options(payload: MessagePayloadDto) -> LinkPreviewOptions:
        if not payload.link_preview_enabled:
            return LinkPreviewOptions(is_disabled=True)

        url = None
        if isinstance(payload.reply_markup, InlineKeyboardMarkup):
            url = next(
                (
                    button.url
                    for row in payload.reply_markup.inline_keyboard
                    for button in row
                    if button.url and button.text.startswith(RAW_BUTTON_TEXT_PREFIX)
                ),
                None,
            )
        return LinkPreviewOptions(is_disabled=False, url=url)

    def _get_media_method(self, media_type: MediaType | None) -> Optional[Callable[..., Any]]:
        if media_type is MediaType.PHOTO:
            return self.bot.send_photo

        if media_type is MediaType.VIDEO:
            return self.bot.send_video

        if media_type is MediaType.DOCUMENT:
            return self.bot.send_document

        if media_type is MediaType.GIF:
            return self.bot.send_animation

        return None

    def _get_translated_text(
        self,
        locale: Locale,
        i18n_key: str,
        i18n_kwargs: dict[str, Any] = {},
    ) -> str:
        if not i18n_key:
            return ""

        i18n = self.translator_hub.get_translator_by_locale(locale)
        translated_text = i18n.get(i18n_key, **i18n_kwargs)

        if i18n_key == "raw-message":
            if "$" in translated_text and i18n_kwargs:
                template = string.Template(translated_text)
                return template.safe_substitute(i18n_kwargs)

        return translated_text

    def _prepare_reply_markup(
        self,
        reply_markup: Optional[AnyKeyboard],
        disable_default_markup: bool,
        delete_after: Optional[int],
        locale: Locale,
        chat_id: int,
    ) -> Optional[AnyKeyboard]:
        close_keyboard = self._get_default_keyboard(get_close_notification_button())

        if reply_markup is None:
            if not disable_default_markup and delete_after is None:
                return self._translate_keyboard_text(close_keyboard, locale)
            return None

        if disable_default_markup or delete_after is not None:
            return self._translate_keyboard_text(reply_markup, locale)

        if isinstance(reply_markup, InlineKeyboardMarkup):
            close_button = get_close_notification_button()
            rows = [
                [button.model_copy(deep=True) for button in row]
                for row in reply_markup.inline_keyboard
            ]
            has_close_button = any(
                button.callback_data == close_button.callback_data for row in rows for button in row
            )
            if not has_close_button:
                rows.append([close_button])
            markup = InlineKeyboardMarkup(inline_keyboard=rows)
            return self._translate_keyboard_text(markup, locale)

        logger.warning(
            f"Unsupported reply_markup type '{type(reply_markup).__name__}' "
            f"for chat '{chat_id}', close button skipped"
        )
        return self._translate_keyboard_text(reply_markup, locale)

    def _get_default_keyboard(self, button: InlineKeyboardButton) -> InlineKeyboardMarkup:
        builder = InlineKeyboardBuilder([[button]])
        return builder.as_markup()

    def _translate_keyboard_text(self, keyboard: AnyKeyboard, locale: Locale) -> AnyKeyboard:
        if isinstance(keyboard, InlineKeyboardMarkup):
            i_rows = []
            for i_row in keyboard.inline_keyboard:
                i_buttons = []
                for i_btn in i_row:
                    btn_dict = i_btn.model_dump()
                    if i_btn.text.startswith(RAW_BUTTON_TEXT_PREFIX):
                        translated = i_btn.text.removeprefix(RAW_BUTTON_TEXT_PREFIX)
                    else:
                        translated = self._get_translated_text(locale, i_btn.text) or i_btn.text
                    clean_text, emoji_id = extract_tg_emoji(translated)
                    btn_dict["text"] = clean_text
                    if emoji_id and not btn_dict.get("icon_custom_emoji_id"):
                        btn_dict["icon_custom_emoji_id"] = emoji_id
                    i_buttons.append(InlineKeyboardButton(**btn_dict))
                i_rows.append(i_buttons)
            return InlineKeyboardMarkup(inline_keyboard=i_rows)

        if isinstance(keyboard, ReplyKeyboardMarkup):
            r_rows = []
            for r_row in keyboard.keyboard:
                r_buttons = []
                for r_btn in r_row:
                    btn_dict = r_btn.model_dump()
                    btn_dict["text"] = self._get_translated_text(locale, r_btn.text) or r_btn.text
                    r_buttons.append(type(r_btn)(**btn_dict))
                r_rows.append(r_buttons)
            return ReplyKeyboardMarkup(keyboard=r_rows, **keyboard.model_dump(exclude={"keyboard"}))

        return keyboard

    async def _schedule_message_deletion(self, chat_id: int, message_id: int, delay: int) -> None:
        logger.debug(f"Schedule msg '{message_id}' deletion in chat '{chat_id}' after '{delay}'s")
        await asyncio.sleep(delay)
        await self.delete_notification(chat_id, message_id)

    async def _clear_reply_markup(self, chat_id: int, message_id: int) -> None:
        try:
            logger.debug(f"Attempting to remove keyboard from notification '{message_id}'")
            await self.bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=None,
            )
            logger.debug(f"Keyboard removed from notification '{message_id}'")
        except Exception as e:
            logger.error(f"Failed to remove keyboard from '{message_id}': {e}")

    def _build_media(self, media: MediaDescriptorDto) -> Union[str, BufferedInputFile, FSInputFile]:
        if media.kind == "file_id":
            return media.value

        if media.kind == "fs":
            return FSInputFile(
                path=media.value,
                filename=media.filename,
            )

        if media.kind == "bytes":
            return BufferedInputFile(
                file=base64.b64decode(media.value),
                filename=media.filename or "file.bin",
            )

        raise ValueError(f"Unsupported media kind '{media.kind}'")

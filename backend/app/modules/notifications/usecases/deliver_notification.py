from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final, Optional, Union

from loguru import logger

from app.core.actor import Actor, SyntheticActor
from app.core.config import AppConfig
from app.core.constants import CUSTOMER_NOTIFICATION_CLOSE_CALLBACK
from app.core.db.uow import UnitOfWork
from app.core.enums import Locale, Role, SessionAudience
from app.core.events import visible_event_ip, visible_payload
from app.core.exceptions import RetryableTaskError
from app.core.security.permissions import Permission, PermissionPolicy
from app.core.usecase import UseCase
from app.modules.notifications.dto import (
    PUSH_URL,
    DeliverNotificationDto,
    NotificationChannel,
    NotificationChatDto,
    PushMessage,
    event_channels,
    group_of,
)
from app.modules.notifications.render import NotificationRenderer, notification_args
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.sources import BotTokenSource, NotificationRendererFactory
from app.modules.notifications.telegram_data import CardData, TelegramCardDataLoader
from app.modules.notifications.telegram_layout import LAYOUTS, build_telegram_card
from app.modules.notifications.telegram_queue import AdminTelegramQueue
from app.modules.notifications.webpush import WebPushSender
from app.modules.recurring_payments import (
    RecurringReason,
)
from app.modules.users import UserDto, UserRepository, visible_user

_RECIPIENT_ROLES: Final[tuple[Role, ...]] = (Role.ADMIN, Role.OWNER)
# push services cap the payload near 4 KB and Telegram a message at 4096 chars;
# a raw backup error can exceed both
MAX_BODY_LENGTH: Final[int] = 1000
# a chat is read by people the shop doesn't know: they see what an admin does, so the
# contacts and addresses of the staff stay hidden
_CHAT_READER: Final[SyntheticActor] = SyntheticActor(
    id=-1, role=Role.ADMIN, name="chat", is_privileged=True, log="[CHAT]"
)


_RECURRING_REASON_EVENTS: Final[frozenset[str]] = frozenset(
    {"RecurringPaymentPausedEvent", "RecurringPaymentExhaustedEvent"}
)


def _for_admins(data: DeliverNotificationDto) -> bool:
    # an auto-renewal pause reaches admins only when the shop, not the customer, must act
    if data.event_type not in _RECURRING_REASON_EVENTS:
        return True
    try:
        return RecurringReason(str(data.payload.get("reason"))).policy.admin_notice
    except ValueError:
        return True


def _wanted_channels(
    user: UserDto, event_type: str, actor_id: Optional[int]
) -> frozenset[NotificationChannel]:
    if user.is_blocked or user.deleted_at is not None or user.id == actor_id:
        return frozenset()
    if not PermissionPolicy.has_permission(user, Permission.NOTIFICATIONS_VIEW):
        return frozenset()
    return event_channels(user, event_type)


def _cut(value: Union[str, int]) -> Union[str, int]:
    if isinstance(value, str) and len(value) > MAX_BODY_LENGTH:
        return value[: MAX_BODY_LENGTH - 1] + "…"
    return value


def _with_gateway_name(
    renderer: NotificationRenderer, locale: Locale, args: dict[str, Union[str, int]]
) -> dict[str, Union[str, int]]:
    gateway = args.get("gateway_type")
    if not isinstance(gateway, str):
        return args
    # the provider's name as the shop shows it, not the enum value
    return {**args, "gateway_type": renderer.text(locale, f"gateway-name.{gateway}") or gateway}


def _visible_card_data(reader: Actor, data: CardData) -> CardData:
    if data.owner is not None and visible_user(reader, data.owner) is None:
        return replace(data, user=None, order=None, subscription=None, used_traffic=None)
    return data


def _close_markup(renderer: NotificationRenderer, locale: Locale) -> Optional[dict[str, Any]]:
    button = renderer.telegram_button(
        locale,
        "btn-customer-notification.close",
        "callback_data",
        CUSTOMER_NOTIFICATION_CLOSE_CALLBACK,
    )
    return {"inline_keyboard": [[button]]} if button else None


def _coalescing_notes(
    renderer: NotificationRenderer, locale: Locale, data: DeliverNotificationDto
) -> str:
    notes = ""
    if data.suppressed:
        count: dict[str, Union[str, int]] = {"count": data.suppressed}
        notes += "\n" + renderer.render_message(locale, "ntf-suppressed", count)
    if data.sources_merged:
        notes += "\n" + renderer.render_message(locale, "ntf-sources-merged", {})
    return notes


@dataclass(frozen=True, kw_only=True)
class _Message:
    """One event as one reader sees it."""

    renderer: NotificationRenderer
    reader: Actor
    locale: Locale
    event_type: str
    payload: dict[str, Any]
    args: dict[str, Union[str, int]]
    title: str
    body: str
    notes: str


def _message(
    renderer: NotificationRenderer,
    reader: Actor,
    locale: Locale,
    data: DeliverNotificationDto,
    staff_roles: Mapping[int, Role],
) -> _Message:
    payload = visible_payload(reader, data.payload, staff_roles)
    ip = visible_event_ip(
        reader,
        data.event_type,
        data.payload,
        data.ip_address,
        staff_roles.get(data.actor_id) if data.actor_id is not None else None,
    )
    args = _with_gateway_name(renderer, locale, notification_args(payload, ip, locale))
    title, body = renderer.render(locale, data.event_type, args)
    if len(body) > MAX_BODY_LENGTH:
        body = body[: MAX_BODY_LENGTH - 1] + "…"
    return _Message(
        renderer=renderer,
        reader=reader,
        locale=locale,
        event_type=data.event_type,
        payload=payload,
        args=args,
        title=title,
        body=body,
        notes=_coalescing_notes(renderer, locale, data),
    )


class DeliverNotificationUseCase(UseCase[DeliverNotificationDto, None]):
    required_permission = None

    def __init__(
        self,
        user_repository: UserRepository,
        notification_repository: NotificationRepository,
        uow: UnitOfWork,
        push_sender: WebPushSender,
        renderer_factory: NotificationRendererFactory,
        bot_token_source: BotTokenSource,
        card_data_loader: TelegramCardDataLoader,
        telegram_queue: AdminTelegramQueue,
        config: AppConfig,
    ) -> None:
        self._user_repository = user_repository
        self._notification_repository = notification_repository
        self._uow = uow
        self._push_sender = push_sender
        self._renderer_factory = renderer_factory
        self._bot_token_source = bot_token_source
        self._card_data_loader = card_data_loader
        self._telegram_queue = telegram_queue
        self._config = config

    async def _card_data(self, data: DeliverNotificationDto) -> CardData:
        layout = LAYOUTS.get(data.event_type)
        if layout is None or not (layout.sections or layout.load_user):
            return CardData()
        return await self._card_data_loader.load(
            layout.sections, data.payload, load_user=layout.load_user
        )

    async def _execute(self, actor: Actor, data: DeliverNotificationDto) -> None:
        group = group_of(data.event_type)
        if group is None or not _for_admins(data):
            return
        try:
            async with self._uow:
                users = await self._user_repository.list_by_roles(_RECIPIENT_ROLES)
                chat = await self._notification_repository.find_chat(group)
            if chat is not None and not chat.takes(data.event_type):
                chat = None
            targets = [(u, _wanted_channels(u, data.event_type, data.actor_id)) for u in users]
            targets = [(u, channels) for u, channels in targets if channels]
            if not targets and chat is None:
                return
            renderer = await self._renderer_factory.build()
            token, proxy = await self._bot_token_source.get_bot_token()
        except Exception as error:
            # nothing sent yet, so running the whole task again is safe
            raise RetryableTaskError(f"Notification for {data.event_type} not sent") from error
        in_telegram = chat is not None or any(
            NotificationChannel.TELEGRAM in channels for _, channels in targets
        )
        card_data = await self._card_data(data) if token and in_telegram else CardData()
        staff_roles = {user.id: user.role for user in users}
        in_chat = False
        if chat is not None and token:
            message = _message(renderer, _CHAT_READER, renderer.default_locale, data, staff_roles)
            in_chat = await self._send_to_chat(token, proxy, chat, message, card_data)
        # what the chat didn't get still reaches the admins
        personal = not in_chat or (chat is not None and chat.also_personal)
        for user, channels in targets:
            message = _message(renderer, user, user.language, data, staff_roles)
            if NotificationChannel.PUSH in channels:
                await self._send_push(user, message)
            if NotificationChannel.TELEGRAM in channels and token and personal:
                await self._send_to_admin(token, proxy, user, message, card_data)

    async def _send_push(self, user: UserDto, message: _Message) -> None:
        try:
            await self._push_sender.send(
                user.id,
                PushMessage(
                    title=message.title,
                    body=message.body + message.notes,
                    url=PUSH_URL,
                    tag=message.event_type,
                ),
                SessionAudience.DASHBOARD,
            )
        except Exception:
            logger.exception(f"Push notification for {user.log} failed")

    async def _send_to_admin(
        self,
        token: str,
        proxy: Optional[str],
        user: UserDto,
        message: _Message,
        card_data: CardData,
    ) -> None:
        if not user.telegram_id:
            return
        try:
            await self._telegram_queue.send(
                token,
                proxy,
                user.telegram_id,
                self._card(message, card_data),
                _close_markup(message.renderer, user.language),
            )
        except Exception:
            logger.exception(f"Telegram notification for {user.log} failed")

    async def _send_to_chat(
        self,
        token: str,
        proxy: Optional[str],
        chat: NotificationChatDto,
        message: _Message,
        card_data: CardData,
    ) -> bool:
        try:
            return await self._telegram_queue.send(
                token,
                proxy,
                chat.chat_id,
                self._card(message, card_data),
                topic_id=chat.topic_id,
                shared=True,
            )
        except Exception:
            logger.exception(f"Telegram notification for the '{chat.group}' chat failed")
            return False

    def _card(self, message: _Message, card_data: CardData) -> str:
        return build_telegram_card(
            message.renderer,
            message.locale,
            event_type=message.event_type,
            payload=message.payload,
            args={k: _cut(v) for k, v in message.args.items()},
            data=_visible_card_data(message.reader, card_data),
            build=self._config.build,
            title=message.title,
            body=message.body,
            notes=message.notes,
        )

from datetime import datetime
from functools import partial
from typing import Final, Optional

from loguru import logger

from app.core.actor import Actor
from app.core.config import AppConfig
from app.core.db.uow import UnitOfWork
from app.core.enums import BroadcastStatus
from app.core.ports import EventPublisher
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.broadcasts.dispatch import DeliverBroadcastDispatch, DeliverBroadcastEmailDispatch
from app.modules.broadcasts.dto import (
    AppAnnouncementDto,
    BroadcastAppAudience,
    BroadcastButtonKind,
    BroadcastDto,
)
from app.modules.broadcasts.events import BroadcastCompletedEvent, BroadcastStartedEvent
from app.modules.broadcasts.ports import AppAnnouncements
from app.modules.broadcasts.recipient_repository import BroadcastRecipientRepository
from app.modules.broadcasts.render import BroadcastRenderer, outgoing_media
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.telegram_api import (
    SendOutcome,
    TelegramClientFactory,
    get_bot_username,
    send_broadcast_message,
)
from app.modules.broadcasts.validation import promocode_is_usable
from app.modules.promocodes import PromocodeRepository
from app.modules.settings import SettingsRepository

_DEEP_LINK_BUTTONS: Final[frozenset[BroadcastButtonKind]] = frozenset(
    {
        BroadcastButtonKind.PROMOCODE,
        BroadcastButtonKind.MENU,
        BroadcastButtonKind.BUY,
        BroadcastButtonKind.SUBSCRIPTIONS,
        BroadcastButtonKind.DEVICES,
        BroadcastButtonKind.RENEW,
        BroadcastButtonKind.REFERRALS,
        BroadcastButtonKind.ENTER_PROMOCODE,
        BroadcastButtonKind.LEGAL_DOCUMENTS,
        BroadcastButtonKind.TASKS,
    }
)


class StartBroadcastUseCase(UseCase[int, None]):
    required_permission = None

    def __init__(
        self,
        broadcast_repository: BroadcastRepository,
        recipient_repository: BroadcastRecipientRepository,
        settings_repository: SettingsRepository,
        promocode_repository: PromocodeRepository,
        client_factory: TelegramClientFactory,
        config: AppConfig,
        deliver_dispatch: DeliverBroadcastDispatch,
        email_dispatch: DeliverBroadcastEmailDispatch,
        uow: UnitOfWork,
        event_publisher: EventPublisher,
        app_announcements: AppAnnouncements,
    ) -> None:
        self._broadcast_repository = broadcast_repository
        self._recipient_repository = recipient_repository
        self._settings_repository = settings_repository
        self._promocode_repository = promocode_repository
        self._client_factory = client_factory
        self._config = config
        self._deliver_dispatch = deliver_dispatch
        self._email_dispatch = email_dispatch
        self._uow = uow
        self._event_publisher = event_publisher
        self._app_announcements = app_announcements

    async def _execute(self, actor: Actor, data: int) -> None:
        now = datetime_now()
        async with self._uow:
            # serializes concurrent starts past the has_sending() check below
            await self._broadcast_repository.lock_starts()
            broadcast = await self._broadcast_repository.try_lock(data)
            if broadcast is None or broadcast.status is not BroadcastStatus.SCHEDULED:
                return
            if broadcast.sends_app:
                await self._publish_in_app(broadcast, now)
                return
            # one broadcast at a time; the next due one is picked up by the tick
            if await self._broadcast_repository.has_sending():
                return
            dropped = False
            if (
                broadcast.promocode_id is not None
                and await promocode_is_usable(self._promocode_repository, broadcast.promocode_id)
                is None
            ):
                await self._broadcast_repository.clear_promocode(data)
                dropped = True
            total = broadcast.total_count
            if broadcast.started_at is None:
                total = await self._recipient_repository.materialize(
                    data,
                    broadcast.audience,
                    broadcast.category,
                    broadcast.delivery,
                    broadcast.email_fallback,
                    now,
                    (await self._settings_repository.get_shop_settings()).zone,
                )
            await self._broadcast_repository.mark_sending(data, total, broadcast.started_at or now)
            await self._event_publisher.publish(
                BroadcastStartedEvent(broadcast_id=data, total=total, promocode_dropped=dropped)
            )
            if broadcast.sends_telegram:
                await self._uow.after_commit(partial(self._deliver_dispatch.kiq, broadcast_id=data))
            if broadcast.sends_email:
                await self._uow.after_commit(partial(self._email_dispatch.kiq, broadcast_id=data))
        logger.info(f"Broadcast '{data}' started for {total} recipients")
        # a retry restarts with started_at set, so the channel gets one post only
        if broadcast.post_to_channel and broadcast.started_at is None:
            await self._post_to_channel(data)

    async def _publish_in_app(self, broadcast: BroadcastDto, now: datetime) -> None:
        audience = broadcast.audience.app_audience
        user_ids: list[int] = []
        if audience is BroadcastAppAudience.CUSTOMERS:
            total = await self._recipient_repository.materialize(
                broadcast.id,
                broadcast.audience,
                broadcast.category,
                broadcast.delivery,
                broadcast.email_fallback,
                now,
                (await self._settings_repository.get_shop_settings()).zone,
            )
            await self._recipient_repository.mark_all_sent(broadcast.id, now)
            user_ids = await self._recipient_repository.list_user_ids(broadcast.id)
        else:
            total = await self._app_announcements.count_installations(
                now, guests_only=audience is BroadcastAppAudience.GUESTS
            )
        await self._app_announcements.publish(
            AppAnnouncementDto(
                broadcast_id=broadcast.id,
                title=broadcast.title or "",
                body=broadcast.contents[broadcast.default_locale].text.strip(),
                button=broadcast.buttons[0].kind if broadcast.buttons else None,
                audience=audience,
                user_ids=user_ids,
            ),
            now,
        )
        await self._broadcast_repository.mark_published(broadcast.id, total, now)
        await self._event_publisher.publish(
            BroadcastStartedEvent(broadcast_id=broadcast.id, total=total, promocode_dropped=False)
        )
        await self._event_publisher.publish(
            BroadcastCompletedEvent(broadcast_id=broadcast.id, sent=total, failed=0, blocked=0)
        )
        logger.info(f"Broadcast '{broadcast.id}' published in the app for {total} recipients")

    async def _post_to_channel(self, broadcast_id: int) -> None:
        async with self._uow:
            broadcast = await self._broadcast_repository.get_by_id(broadcast_id)
            bot = await self._settings_repository.get_bot_settings()
            requirements = await self._settings_repository.get_bot_requirements()
            code = (
                await promocode_is_usable(self._promocode_repository, broadcast.promocode_id)
                if broadcast.promocode_id is not None
                else None
            )
        channel_id = requirements.channel_id
        if bot.token is None or channel_id is None:
            logger.warning(f"Broadcast '{broadcast_id}' channel post skipped: bot not configured")
            return
        renderer = BroadcastRenderer(broadcast, promocode_code=code)
        token = bot.token.get_secret_value()
        try:
            async with self._client_factory.open(token, bot.proxy) as client:
                username: Optional[str] = None
                if any(b.kind in _DEEP_LINK_BUTTONS for b in broadcast.buttons):
                    username = bot.username or await get_bot_username(client)
                    if username is None:
                        logger.warning(
                            f"Broadcast '{broadcast_id}' channel post: bot username unknown, "
                            "buttons that open the bot omitted"
                        )
                message = renderer.render_channel(username)
                result = await send_broadcast_message(
                    client,
                    channel_id,
                    message.text,
                    message.reply_markup,
                    outgoing_media(self._config.media_dir, broadcast),
                    broadcast.link_preview,
                )
        except FileNotFoundError:
            logger.warning(f"Broadcast '{broadcast_id}' channel post skipped: media file missing")
            return
        if result.outcome is not SendOutcome.SENT:
            logger.warning(f"Broadcast '{broadcast_id}' channel post refused: {result.error}")
            return
        async with self._uow:
            await self._broadcast_repository.set_channel_post(
                broadcast_id, channel_id, result.message_id, result.file_id
            )

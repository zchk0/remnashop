from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.enums import BroadcastChannel
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.broadcasts.dto import (
    AudiencePreviewDto,
    BroadcastAppAudience,
    PreviewAudienceDto,
)
from app.modules.broadcasts.ports import AppAnnouncements
from app.modules.broadcasts.recipient_repository import BroadcastRecipientRepository
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.validation import validate_audience
from app.modules.settings import SettingsRepository


class PreviewBroadcastAudienceUseCase(UseCase[PreviewAudienceDto, AudiencePreviewDto]):
    required_permission = Permission.BROADCASTS_UPDATE

    def __init__(
        self,
        broadcast_repository: BroadcastRepository,
        recipient_repository: BroadcastRecipientRepository,
        uow: UnitOfWork,
        settings_repository: SettingsRepository,
        app_announcements: AppAnnouncements,
    ) -> None:
        self._app_announcements = app_announcements
        self._settings_repository = settings_repository
        self._broadcast_repository = broadcast_repository
        self._recipient_repository = recipient_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: PreviewAudienceDto) -> AudiencePreviewDto:
        validate_audience(data.audience)
        app_audience = data.audience.app_audience
        async with self._uow:
            if app_audience is not BroadcastAppAudience.CUSTOMERS:
                total = await self._app_announcements.count_installations(
                    datetime_now(), guests_only=app_audience is BroadcastAppAudience.GUESTS
                )
                return AudiencePreviewDto(
                    total=total, by_locale={}, by_channel={BroadcastChannel.APP: total}
                )
            zone = (await self._settings_repository.get_shop_settings()).zone
            return await self._recipient_repository.count_audience(
                data.audience,
                data.category,
                data.delivery,
                data.email_fallback,
                datetime_now(),
                zone,
            )

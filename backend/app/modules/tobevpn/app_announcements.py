from datetime import datetime
from typing import Final, Optional
from uuid import UUID, uuid5

from app.modules.broadcasts import AppAnnouncementDto, BroadcastAppAudience, BroadcastButtonKind
from app.modules.tobevpn.dto import NOTIFICATION_LIFETIME
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from app.modules.tobevpn.push_repository import DevicePushRepository

_NAMESPACE: Final[UUID] = UUID("5b0a5e0c-6c0f-4b52-9f0e-2f6f3f1f7a10")
_ACTIONS: Final[dict[BroadcastButtonKind, str]] = {
    BroadcastButtonKind.APP_PLANS: "plans",
    BroadcastButtonKind.APP_CHANNEL: "channel",
    BroadcastButtonKind.APP_YEAR_SUMMARY: "year_summary",
}


def _notification_id(broadcast_id: int) -> UUID:
    return uuid5(_NAMESPACE, str(broadcast_id))


class DeviceAnnouncements:
    """Broadcasts' AppAnnouncements port."""

    def __init__(
        self, notifications: DeviceNotificationRepository, pushes: DevicePushRepository
    ) -> None:
        self._notifications = notifications
        self._pushes = pushes

    async def count_installations(self, now: datetime, *, guests_only: bool) -> int:
        return await self._pushes.count_installations(now, guests_only=guests_only)

    async def publish(self, announcement: AppAnnouncementDto, now: datetime) -> None:
        notification_id = _notification_id(announcement.broadcast_id)
        is_public = announcement.audience is BroadcastAppAudience.EVERYONE
        guests_only = announcement.audience is BroadcastAppAudience.GUESTS
        await self._notifications.create(
            notification_id,
            title=announcement.title,
            body=announcement.body,
            action=_ACTIONS[announcement.button] if announcement.button else None,
            is_public=is_public,
            guests_only=guests_only,
            published_at=now,
            expires_at=now + NOTIFICATION_LIFETIME,
        )
        await self._notifications.add_customers(notification_id, announcement.user_ids)
        # without a Firebase key the rows wait and go with the announcement
        await self._pushes.enqueue(
            notification_id, is_public=is_public, guests_only=guests_only, now=now
        )

    async def withdraw(self, broadcast_id: int) -> bool:
        return await self._notifications.delete(_notification_id(broadcast_id))

    async def count_reads(self, broadcast_id: int) -> Optional[int]:
        return await self._notifications.count_reads(_notification_id(broadcast_id))

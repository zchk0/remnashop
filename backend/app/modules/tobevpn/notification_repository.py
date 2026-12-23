from datetime import datetime
from typing import Final, Optional
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import (
    DeviceNotificationDto,
    DeviceNotificationItemDto,
    NotificationReaderDto,
    ScheduledNotificationDto,
)

_VISIBLE: Final[str] = """
    FROM tobevpn.tobevpn_notifications AS n
    LEFT JOIN tobevpn.tobevpn_notification_reads AS r
      ON r.notification_id = n.id AND r.reader = :reader
   WHERE (n.is_public
          OR (n.guests_only AND CAST(:is_guest AS boolean))
          OR (NOT n.is_public AND NOT n.guests_only AND EXISTS (
                SELECT FROM tobevpn.tobevpn_notification_recipients AS a
                 WHERE a.notification_id = n.id AND a.user_id = CAST(:user_id AS integer))))
     AND n.scheduled_delivery IS NULL
     AND n.published_at <= statement_timestamp()
     AND n.expires_at > statement_timestamp()
"""


class DeviceNotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_visible(
        self, reader: NotificationReaderDto, *, preview_length: int, limit: int
    ) -> list[DeviceNotificationItemDto]:
        result = await self._session.execute(
            text(f"""
                SELECT n.id, n.title, left(n.body, :preview_length) AS preview,
                       n.published_at, r.read_at
                {_VISIBLE}
                 ORDER BY n.published_at DESC, n.id DESC
                 LIMIT :limit
            """),
            {**self._reader_params(reader), "preview_length": preview_length, "limit": limit},
        )
        return [self._to_item_dto(row) for row in result.mappings()]

    async def find_visible(
        self, notification_id: UUID, reader: NotificationReaderDto, *, for_read_mark: bool = False
    ) -> Optional[DeviceNotificationDto]:
        # the lock keeps the row from being deleted before the mark that references it
        lock = "FOR KEY SHARE OF n" if for_read_mark else ""
        result = await self._session.execute(
            text(f"""
                SELECT n.id, n.title, n.body, n.action, n.published_at, r.read_at
                {_VISIBLE} AND n.id = :notification_id
                {lock}
            """),
            {**self._reader_params(reader), "notification_id": notification_id},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def mark_read(
        self, notification_id: UUID, reader: NotificationReaderDto, now: datetime
    ) -> datetime:
        """The first mark wins; a repeated one gets its date."""
        params = {"notification_id": notification_id, "reader": reader.key}
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.tobevpn_notification_reads (notification_id, reader, read_at)
                VALUES (:notification_id, :reader, :now)
                ON CONFLICT DO NOTHING
            """),
            {**params, "now": now},
        )
        result = await self._session.execute(
            text("""
                SELECT read_at FROM tobevpn.tobevpn_notification_reads
                 WHERE notification_id = :notification_id AND reader = :reader
            """),
            params,
        )
        read_at: datetime = result.scalar_one()
        return read_at

    async def create(
        self,
        notification_id: UUID,
        *,
        title: str,
        body: str,
        action: Optional[str],
        is_public: bool,
        guests_only: bool,
        published_at: datetime,
        expires_at: datetime,
    ) -> None:
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.tobevpn_notifications
                       (id, title, body, action, is_public, guests_only, published_at, expires_at)
                VALUES (:id, :title, :body, :action, :is_public, :guests_only,
                        :published_at, :expires_at)
            """),
            {
                "id": notification_id,
                "title": title,
                "body": body,
                "action": action,
                "is_public": is_public,
                "guests_only": guests_only,
                "published_at": published_at,
                "expires_at": expires_at,
            },
        )

    async def add_customers(self, notification_id: UUID, user_ids: list[int]) -> None:
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.tobevpn_notification_recipients (notification_id, user_id)
                SELECT CAST(:notification_id AS uuid), unnest(CAST(:user_ids AS integer[]))
            """),
            {"notification_id": notification_id, "user_ids": user_ids},
        )

    async def delete(self, notification_id: UUID) -> bool:
        deleted = await self._session.scalar(
            text("DELETE FROM tobevpn.tobevpn_notifications WHERE id = :id RETURNING id"),
            {"id": notification_id},
        )
        return deleted is not None

    async def count_reads(self, notification_id: UUID) -> Optional[int]:
        """None when the announcement is gone."""
        reads: Optional[int] = await self._session.scalar(
            text("""
                SELECT (SELECT count(*) FROM tobevpn.tobevpn_notification_reads AS r
                         WHERE r.notification_id = n.id)
                  FROM tobevpn.tobevpn_notifications AS n
                 WHERE n.id = :id AND n.expires_at > statement_timestamp()
            """),
            {"id": notification_id},
        )
        return reads

    async def lock_due(self, now: datetime, *, limit: int) -> list[ScheduledNotificationDto]:
        result = await self._session.execute(
            text("""
                SELECT id, scheduled_delivery AS delivery
                  FROM tobevpn.tobevpn_notifications
                 WHERE jsonb_typeof(scheduled_delivery) = 'object'
                   AND published_at <= :now AND expires_at > :now
                 ORDER BY published_at, id
                 LIMIT :limit
                   FOR UPDATE SKIP LOCKED
            """).columns(delivery=JSONB),
            {"now": now, "limit": limit},
        )
        return [self._to_scheduled_dto(row) for row in result.mappings()]

    async def add_recipients(self, notification: ScheduledNotificationDto) -> None:
        # the current subscription is chosen as in DeviceSubscriptionRepository.find_current
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.tobevpn_notification_recipients (notification_id, user_id)
                SELECT CAST(:notification_id AS uuid), u.id
                  FROM public.users AS u
                  LEFT JOIN LATERAL (
                        SELECT s.id, s.status::text AS status, s.is_trial, s.plan_snapshot
                          FROM public.subscriptions AS s
                          LEFT JOIN tobevpn.profile AS p ON p.user_id = s.user_id
                         WHERE s.user_id = u.id AND s.status <> 'DELETED'
                         ORDER BY (s.id = p.current_subscription_id) DESC NULLS LAST,
                                  (s.status = 'ACTIVE') DESC, s.created_at DESC, s.id DESC
                         LIMIT 1
                       ) AS s ON true
                 WHERE NOT u.is_blocked AND u.deleted_at IS NULL
                   AND EXISTS (
                        SELECT FROM tobevpn.linked_devices AS d
                         WHERE d.telegram_id = u.telegram_id
                           AND (CAST(:telegram_linked_only AS boolean)
                                OR d.platform IN ('android', 'desktop', 'windows', 'linux', 'macos')
                                OR d.device_type = 'desktop'))
                   AND (CAST(:telegram_linked_only AS boolean)
                        OR CASE CAST(:audience AS text)
                             WHEN 'UNSUBSCRIBED' THEN s.id IS NULL
                             WHEN 'TRIAL' THEN s.is_trial
                             WHEN 'EXPIRED' THEN s.status = 'EXPIRED'
                             WHEN 'PLAN' THEN s.status = 'ACTIVE' AND
                                  (s.plan_snapshot->>'plan_id')::int = CAST(:plan_id AS integer)
                             ELSE s.status = 'ACTIVE'
                           END)
                ON CONFLICT DO NOTHING
            """),
            {
                "notification_id": notification.id,
                "telegram_linked_only": notification.telegram_linked_only,
                "audience": notification.audience.value,
                "plan_id": notification.plan_id,
            },
        )

    async def mark_published(
        self, notification: ScheduledNotificationDto, now: datetime, expires_at: datetime
    ) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.tobevpn_notifications
                   SET is_public = :is_public, guests_only = :guests_only,
                       scheduled_delivery = NULL, published_at = :now, expires_at = :expires_at
                 WHERE id = :id
            """),
            {
                "id": notification.id,
                "is_public": notification.is_public,
                "guests_only": notification.guests_only,
                "now": now,
                "expires_at": expires_at,
            },
        )

    async def delete_expired(self, now: datetime) -> int:
        result = await self._session.scalars(
            text("DELETE FROM tobevpn.tobevpn_notifications WHERE expires_at <= :now RETURNING id"),
            {"now": now},
        )
        return len(result.all())

    def _reader_params(self, reader: NotificationReaderDto) -> dict[str, object]:
        return {"reader": reader.key, "user_id": reader.user_id, "is_guest": reader.is_guest}

    def _to_item_dto(self, row: RowMapping) -> DeviceNotificationItemDto:
        return DeviceNotificationItemDto(**row)

    def _to_dto(self, row: RowMapping) -> DeviceNotificationDto:
        return DeviceNotificationDto(**row)

    def _to_scheduled_dto(self, row: RowMapping) -> ScheduledNotificationDto:
        return ScheduledNotificationDto.model_validate({**row["delivery"], "id": row["id"]})

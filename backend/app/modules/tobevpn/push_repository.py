from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import DevicePushDto
from app.modules.tobevpn.exceptions import PushTokenConflictError

_ACTIVE_SESSION: Final[str] = """
    s.platform = 'android' AND s.revoked_at IS NULL
    AND s.refresh_expires_at > :now AND s.push_token IS NOT NULL
"""


def _may_receive(is_public: str, guests_only: str, notification_id: str) -> str:
    # an addressed one goes only to a device whose account is still the one that signed in
    return f"""
        u.is_blocked IS NOT TRUE AND (
            {is_public}
            OR ({guests_only} AND d.telegram_id IS NULL)
            OR (NOT {is_public} AND NOT {guests_only}
                AND s.verified_telegram_id = d.telegram_id
                AND EXISTS (SELECT FROM tobevpn.tobevpn_notification_recipients AS a
                             WHERE a.notification_id = {notification_id} AND a.user_id = u.id)))
    """


_DEVICE_OWNER: Final[str] = """
    JOIN tobevpn.linked_devices AS d ON d.device_id = s.device_id
    LEFT JOIN public.users AS u ON u.telegram_id = d.telegram_id AND u.deleted_at IS NULL
"""


class DevicePushRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def register_token(self, device_id: str, session_id: UUID, token: str) -> bool:
        params = {"device_id": device_id, "token": token}
        try:
            # an installation restored under a new device id brings its token along
            await self._session.execute(
                text("""
                    UPDATE tobevpn.device_sessions SET push_token = NULL
                     WHERE push_token = :token AND device_id <> :device_id
                """),
                params,
            )
            registered = await self._session.scalar(
                text("""
                    UPDATE tobevpn.device_sessions SET push_token = :token
                     WHERE device_id = :device_id AND session_id = :session_id
                       AND platform = 'android' AND revoked_at IS NULL
                    RETURNING id
                """),
                {**params, "session_id": session_id},
            )
        except IntegrityError as error:
            raise PushTokenConflictError from error
        return registered is not None

    async def forget_token(self, push: DevicePushDto) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.device_sessions SET push_token = NULL
                 WHERE device_id = :device_id AND session_id = :session_id AND push_token = :token
            """),
            {
                "device_id": push.device_id,
                "session_id": push.session_id,
                "token": push.token.get_secret_value(),
            },
        )

    async def enqueue(
        self, notification_id: UUID, *, is_public: bool, guests_only: bool, now: datetime
    ) -> None:
        may_receive = _may_receive(
            "CAST(:is_public AS boolean)",
            "CAST(:guests_only AS boolean)",
            "CAST(:notification_id AS uuid)",
        )
        await self._session.execute(
            text(f"""
                INSERT INTO tobevpn.tobevpn_push_deliveries
                       (notification_id, device_id, device_session_id, available_at)
                SELECT CAST(:notification_id AS uuid), s.device_id, s.session_id, :now
                  FROM tobevpn.device_sessions AS s
                  {_DEVICE_OWNER}
                 WHERE {_ACTIVE_SESSION} AND {may_receive}
                ON CONFLICT DO NOTHING
            """),
            {
                "notification_id": notification_id,
                "is_public": is_public,
                "guests_only": guests_only,
                "now": now,
            },
        )

    async def count_installations(self, now: datetime, *, guests_only: bool) -> int:
        """Signed-in devices that show the feed."""
        count = await self._session.scalar(
            text(f"""
                SELECT count(DISTINCT s.device_id) FROM tobevpn.device_sessions AS s
                  {_DEVICE_OWNER}
                 WHERE s.revoked_at IS NULL AND s.refresh_expires_at > :now
                   AND (d.platform IN ('android', 'desktop', 'windows', 'linux', 'macos')
                        OR d.device_type = 'desktop')
                   AND u.is_blocked IS NOT TRUE
                   AND (NOT CAST(:guests_only AS boolean) OR d.telegram_id IS NULL)
            """),
            {"now": now, "guests_only": guests_only},
        )
        return count or 0

    async def claim(self, now: datetime, lease_until: datetime, *, limit: int) -> list[int]:
        """Takes due rows for one sender; an unfinished one is due again after the lease."""
        result = await self._session.scalars(
            text("""
                WITH due AS MATERIALIZED (
                    SELECT id FROM tobevpn.tobevpn_push_deliveries
                     WHERE available_at <= :now
                     ORDER BY available_at, id
                     LIMIT :limit
                       FOR UPDATE SKIP LOCKED
                )
                UPDATE tobevpn.tobevpn_push_deliveries AS p
                   SET available_at = :lease_until, attempts = p.attempts + 1
                  FROM due WHERE p.id = due.id
                RETURNING p.id
            """),
            {"now": now, "lease_until": lease_until, "limit": limit},
        )
        return list(result)

    async def list_sendable(
        self, ids: list[int], now: datetime, published_after: datetime
    ) -> list[DevicePushDto]:
        """The claimed ones whose device may still receive them."""
        result = await self._session.execute(
            text(f"""
                SELECT p.id, p.attempts, p.device_id, p.device_session_id AS session_id,
                       n.id AS notification_id, n.title, n.body, n.action, n.published_at,
                       s.push_token AS token
                  FROM tobevpn.tobevpn_push_deliveries AS p
                  JOIN tobevpn.tobevpn_notifications AS n ON n.id = p.notification_id
                  JOIN tobevpn.device_sessions AS s
                    ON s.device_id = p.device_id AND s.session_id = p.device_session_id
                  {_DEVICE_OWNER}
                 WHERE p.id = ANY(:ids) AND n.published_at > :published_after
                   AND {_ACTIVE_SESSION} AND {_may_receive("n.is_public", "n.guests_only", "n.id")}
            """),
            {"ids": ids, "now": now, "published_after": published_after},
        )
        return [self._to_dto(row) for row in result.mappings()]

    async def finish(self, ids: list[int], lease_until: datetime) -> None:
        await self._session.execute(
            text("""
                DELETE FROM tobevpn.tobevpn_push_deliveries
                 WHERE id = ANY(:ids) AND available_at = :lease_until
            """),
            {"ids": ids, "lease_until": lease_until},
        )

    async def postpone(self, push_id: int, until: datetime, lease_until: datetime) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.tobevpn_push_deliveries SET available_at = :until
                 WHERE id = :id AND available_at = :lease_until
            """),
            {"id": push_id, "until": until, "lease_until": lease_until},
        )

    def _to_dto(self, row: RowMapping) -> DevicePushDto:
        return DevicePushDto.model_validate(dict(row))

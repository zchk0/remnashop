from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import (
    AppliedPromocodeDto,
    DeviceReferralDto,
    DeviceReferralUserDto,
    DeviceSessionDto,
    DeviceSubscriptionRefDto,
    OpenDeviceSessionDto,
    RotateDeviceSessionDto,
)
from app.modules.tobevpn.session_tokens import token_digest


class DeviceSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_active(self, token: str) -> Optional[DeviceSessionDto]:
        result = await self._session.execute(
            text("""
                SELECT s.session_id, s.device_id, s.verified_telegram_id,
                       d.telegram_id, d.panel_user_uuid, d.panel_user_id, d.short_uuid,
                       s.platform, d.anon_traffic_bytes
                  FROM tobevpn.device_sessions AS s
                  LEFT JOIN tobevpn.linked_devices AS d ON d.device_id = s.device_id
                 WHERE s.access_token_hash = :digest
                   AND s.revoked_at IS NULL
                   AND s.access_expires_at > statement_timestamp()
            """),
            {"digest": token_digest(token)},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def open(self, data: OpenDeviceSessionDto) -> None:
        """A new sign-in of the device: everything issued to the previous one stops working."""
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.device_sessions AS s
                       (device_id, session_id, access_token_hash, refresh_token_hash,
                        access_expires_at, refresh_expires_at, platform, integrity_token_hash,
                        last_used_at)
                VALUES (:device_id, gen_random_uuid(), :access_hash, :refresh_hash,
                        :access_expires_at, :refresh_expires_at, :platform, :integrity_hash, :now)
                ON CONFLICT (device_id) DO UPDATE
                   SET session_id = EXCLUDED.session_id,
                       access_token_hash = EXCLUDED.access_token_hash,
                       refresh_token_hash = EXCLUDED.refresh_token_hash,
                       access_expires_at = EXCLUDED.access_expires_at,
                       refresh_expires_at = EXCLUDED.refresh_expires_at,
                       platform = COALESCE(EXCLUDED.platform, s.platform),
                       integrity_token_hash =
                           COALESCE(EXCLUDED.integrity_token_hash, s.integrity_token_hash),
                       last_used_at = EXCLUDED.last_used_at, revoked_at = NULL,
                       verified_telegram_id = NULL, push_token = NULL, updated_at = now()
            """),
            {
                "device_id": data.device_id,
                "access_hash": data.access_hash,
                "refresh_hash": data.refresh_hash,
                "access_expires_at": data.access_expires_at,
                "refresh_expires_at": data.refresh_expires_at,
                "platform": data.platform,
                "integrity_hash": data.integrity_hash,
                "now": data.now,
            },
        )

    async def rotate(self, data: RotateDeviceSessionDto) -> Optional[str]:
        """The session's device, None when the token isn't valid or was just used."""
        device_id: Optional[str] = await self._session.scalar(
            text("""
                UPDATE tobevpn.device_sessions
                   SET access_token_hash = :access_hash, refresh_token_hash = :refresh_hash,
                       access_expires_at = :access_expires_at,
                       refresh_expires_at = :refresh_expires_at,
                       last_used_at = :now, updated_at = now()
                 WHERE refresh_token_hash = :used_hash AND revoked_at IS NULL
                   AND refresh_expires_at > :now
                RETURNING device_id
            """),
            {
                "used_hash": data.used_hash,
                "access_hash": data.access_hash,
                "refresh_hash": data.refresh_hash,
                "access_expires_at": data.access_expires_at,
                "refresh_expires_at": data.refresh_expires_at,
                "now": data.now,
            },
        )
        return device_id

    async def revoke(
        self, device_id: str, now: datetime, *, session_id: Optional[UUID] = None
    ) -> None:
        """Ends the device's session, or only that very one when it is named."""
        await self._session.execute(
            text("""
                UPDATE tobevpn.device_sessions
                   SET revoked_at = :now, verified_telegram_id = NULL, push_token = NULL,
                       updated_at = now()
                 WHERE device_id = :device_id AND revoked_at IS NULL
                   AND session_id = COALESCE(CAST(:session_id AS uuid), session_id)
            """),
            {"device_id": device_id, "session_id": session_id, "now": now},
        )

    async def verify_telegram(self, device_id: str, session_id: UUID, telegram_id: int) -> bool:
        """False when that very session is over."""
        row_id = await self._session.scalar(
            text("""
                UPDATE tobevpn.device_sessions
                   SET verified_telegram_id = :telegram_id, updated_at = now()
                 WHERE device_id = :device_id AND session_id = :session_id AND revoked_at IS NULL
                RETURNING id
            """),
            {"device_id": device_id, "session_id": session_id, "telegram_id": telegram_id},
        )
        return row_id is not None

    async def delete_expired(self, now: datetime) -> int:
        result = await self._session.execute(
            text("""
                DELETE FROM tobevpn.device_sessions WHERE refresh_expires_at < :now RETURNING id
            """),
            {"now": now},
        )
        return len(result.all())

    def _to_dto(self, row: RowMapping) -> DeviceSessionDto:
        return DeviceSessionDto.model_validate(dict(row))


class DevicePromocodeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_user_id(self, telegram_id: int) -> Optional[int]:
        user_id: Optional[int] = await self._session.scalar(
            text("""
                SELECT id FROM public.users
                 WHERE telegram_id = :telegram_id AND deleted_at IS NULL
            """),
            {"telegram_id": telegram_id},
        )
        return user_id

    async def list_applied(
        self, user_id: int, *, limit: int, offset: int
    ) -> tuple[list[AppliedPromocodeDto], int]:
        total = await self._session.scalar(
            text("""
                SELECT count(*) FROM tobevpn.promocode_activations
                 WHERE user_id = :user_id AND status = 'APPLIED'
            """),
            {"user_id": user_id},
        )
        result = await self._session.execute(
            text("""
                SELECT id, COALESCE(promocode_id, deleted_promocode_id) AS promocode_id,
                       code_snapshot AS code,
                       reward_type_snapshot::text AS reward_type, reward_snapshot AS reward,
                       plan_snapshot, activated_at
                  FROM tobevpn.promocode_activations
                 WHERE user_id = :user_id AND status = 'APPLIED'
                 ORDER BY activated_at DESC, id DESC
                 LIMIT :limit OFFSET :offset
            """).columns(plan_snapshot=JSONB),
            {"user_id": user_id, "limit": limit, "offset": offset},
        )
        return [self._to_dto(row) for row in result.mappings()], total or 0

    def _to_dto(self, row: RowMapping) -> AppliedPromocodeDto:
        return AppliedPromocodeDto.model_validate(dict(row))


class DeviceReferralRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_referrer(self, user_id: int) -> Optional[DeviceReferralUserDto]:
        result = await self._session.execute(
            text("""
                SELECT u.id, u.telegram_id, u.name AS display_name
                  FROM public.referrals AS r
                  JOIN public.users AS u ON u.id = r.referrer_id AND u.deleted_at IS NULL
                 WHERE r.referred_id = :user_id
            """),
            {"user_id": user_id},
        )
        row = result.mappings().one_or_none()
        return self._to_user_dto(row) if row is not None else None

    async def list_invited(
        self, user_id: int, *, limit: int, offset: int
    ) -> tuple[list[DeviceReferralDto], int]:
        total = await self._session.scalar(
            text("""
                SELECT count(*) FROM public.referrals AS r
                  JOIN public.users AS u ON u.id = r.referred_id AND u.deleted_at IS NULL
                 WHERE r.referrer_id = :user_id
            """),
            {"user_id": user_id},
        )
        result = await self._session.execute(
            text("""
                SELECT r.id, u.telegram_id, u.name AS display_name, r.level, r.created_at
                  FROM public.referrals AS r
                  JOIN public.users AS u ON u.id = r.referred_id AND u.deleted_at IS NULL
                 WHERE r.referrer_id = :user_id
                 ORDER BY r.created_at DESC, r.id DESC
                 LIMIT :limit OFFSET :offset
            """),
            {"user_id": user_id, "limit": limit, "offset": offset},
        )
        return [self._to_dto(row) for row in result.mappings()], total or 0

    def _to_user_dto(self, row: RowMapping) -> DeviceReferralUserDto:
        return DeviceReferralUserDto.model_validate(dict(row))

    def _to_dto(self, row: RowMapping) -> DeviceReferralDto:
        return DeviceReferralDto.model_validate(dict(row))


class DeviceSubscriptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_current(self, user_id: int) -> Optional[DeviceSubscriptionRefDto]:
        """The one the apps show: the chosen one, else the newest active, else the newest."""
        result = await self._session.execute(
            text("""
                SELECT s.id, s.remnawave_user_id, e.user_remna_id
                  FROM public.subscriptions AS s
                  LEFT JOIN tobevpn.profile AS p ON p.user_id = s.user_id
                  LEFT JOIN tobevpn.subscription_extra AS e
                    ON e.subscription_id = s.id AND e.panel_user_id = s.remnawave_user_id
                 WHERE s.user_id = :user_id AND s.status <> 'DELETED'
                 ORDER BY (s.id = p.current_subscription_id) DESC NULLS LAST,
                          (s.status = 'ACTIVE') DESC, s.created_at DESC, s.id DESC
                 LIMIT 1
            """),
            {"user_id": user_id},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    def _to_dto(self, row: RowMapping) -> DeviceSubscriptionRefDto:
        return DeviceSubscriptionRefDto.model_validate(dict(row))


class DevicePlanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_showing_discount(self) -> set[int]:
        """Ids of the plans whose longer periods are labelled with what they save."""
        result = await self._session.scalars(
            text("SELECT plan_id FROM tobevpn.plan_flags WHERE show_duration_discount")
        )
        return set(result)

from hashlib import sha256
from typing import Optional

import orjson
from sqlalchemy import RowMapping, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import (
    AppliedPromocodeDto,
    DeviceReferralDto,
    DeviceReferralUserDto,
    DeviceSessionDto,
    DeviceSubscriptionRefDto,
)


class DeviceSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_active(self, token: str) -> Optional[DeviceSessionDto]:
        # stored hashes cover the JSON string, including the surrounding quotes
        digest = sha256(orjson.dumps(token)).hexdigest()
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
            {"digest": digest},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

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
                SELECT id, promocode_id, code_snapshot AS code,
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

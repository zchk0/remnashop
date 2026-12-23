from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import DeviceSignInRequestDto, TvPairingDto


class DeviceSignInRepository:
    """Sign-ins an app asked for and its owner confirms in the bot."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def open(self, token: str, *, device_id: str, session_id: UUID) -> bool:
        """False when the token belongs to another session."""
        row_id = await self._session.scalar(
            text("""
                INSERT INTO tobevpn.auth_tokens AS t (token, device_id, status, device_session_id)
                VALUES (:token, :device_id, 'pending', :session_id)
                ON CONFLICT (token) DO UPDATE SET updated_at = t.updated_at
                 WHERE t.device_id = EXCLUDED.device_id
                   AND t.device_session_id = EXCLUDED.device_session_id
                RETURNING id
            """),
            {"token": token, "device_id": device_id, "session_id": session_id},
        )
        return row_id is not None

    async def find(self, token: str) -> Optional[DeviceSignInRequestDto]:
        result = await self._session.execute(
            text("""
                SELECT device_id, device_session_id, status, telegram_id, short_uuid, created_at
                  FROM tobevpn.auth_tokens WHERE token = :token
            """),
            {"token": token},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def find_confirmable(
        self, token: str, *, now: datetime, created_after: datetime
    ) -> Optional[DeviceSignInRequestDto]:
        """Only while the session that asked is still the device's own."""
        result = await self._session.execute(
            text("""
                SELECT t.device_id, t.device_session_id, t.status, t.telegram_id, t.short_uuid,
                       t.created_at
                  FROM tobevpn.auth_tokens AS t
                  JOIN tobevpn.device_sessions AS s
                    ON s.device_id = t.device_id AND s.session_id = t.device_session_id
                 WHERE t.token = :token AND t.status = 'pending'
                   AND t.created_at > :created_after
                   AND s.revoked_at IS NULL AND s.refresh_expires_at > :now
            """),
            {"token": token, "now": now, "created_after": created_after},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def complete(self, token: str, *, telegram_id: int, short_uuid: str) -> bool:
        """False when another confirmation came first."""
        row_id = await self._session.scalar(
            text("""
                UPDATE tobevpn.auth_tokens
                   SET status = 'completed', telegram_id = :telegram_id, short_uuid = :short_uuid,
                       updated_at = now()
                 WHERE token = :token AND status = 'pending'
                RETURNING id
            """),
            {"token": token, "telegram_id": telegram_id, "short_uuid": short_uuid},
        )
        return row_id is not None

    async def delete_unanswered(self, created_before: datetime) -> int:
        result = await self._session.execute(
            text("""
                DELETE FROM tobevpn.auth_tokens
                 WHERE status = 'pending' AND created_at < :created_before
                RETURNING id
            """),
            {"created_before": created_before},
        )
        return len(result.all())

    def _to_dto(self, row: RowMapping) -> DeviceSignInRequestDto:
        return DeviceSignInRequestDto.model_validate(dict(row))


class TvPairingRepository:
    """Codes a TV shows and a signed-in phone confirms."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, code: str, *, device_id: str, session_id: UUID) -> None:
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.tv_pairing_codes (code, device_id, status, device_session_id)
                VALUES (:code, :device_id, 'pending', :session_id)
            """),
            {"code": code, "device_id": device_id, "session_id": session_id},
        )

    async def find(self, code: str) -> Optional[TvPairingDto]:
        result = await self._session.execute(
            text("""
                SELECT device_id, device_session_id, status, telegram_id, created_at
                  FROM tobevpn.tv_pairing_codes WHERE code = :code
            """),
            {"code": code},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def complete(self, code: str, telegram_id: int) -> bool:
        """False when another confirmation came first."""
        row_id = await self._session.scalar(
            text("""
                UPDATE tobevpn.tv_pairing_codes
                   SET status = 'completed', telegram_id = :telegram_id, updated_at = now()
                 WHERE code = :code AND status = 'pending'
                RETURNING id
            """),
            {"code": code, "telegram_id": telegram_id},
        )
        return row_id is not None

    async def delete_old(self, created_before: datetime) -> int:
        result = await self._session.execute(
            text("""
                DELETE FROM tobevpn.tv_pairing_codes WHERE created_at < :created_before
                RETURNING id
            """),
            {"created_before": created_before},
        )
        return len(result.all())

    def _to_dto(self, row: RowMapping) -> TvPairingDto:
        return TvPairingDto.model_validate(dict(row))

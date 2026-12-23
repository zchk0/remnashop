from hashlib import blake2b
from typing import Optional

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tobevpn.dto import BindDeviceDto, LinkedDeviceDto


class LinkedDeviceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_account(self, telegram_id: int) -> None:
        """One binding change of an account at a time; the old device service takes the same key."""
        digest = blake2b(f"linked-device:{telegram_id}".encode(), digest_size=8).digest()
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int.from_bytes(digest, byteorder="big", signed=True)},
        )

    async def find(self, device_id: str) -> Optional[LinkedDeviceDto]:
        result = await self._session.execute(
            text("""
                SELECT device_id, telegram_id, panel_user_uuid, panel_user_id, short_uuid,
                       device_name, device_type, platform, anon_traffic_bytes
                  FROM tobevpn.linked_devices WHERE device_id = :device_id
            """),
            {"device_id": device_id},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def find_for_update(self, device_id: str) -> Optional[LinkedDeviceDto]:
        await self._session.execute(
            text("SELECT FROM tobevpn.linked_devices WHERE device_id = :device_id FOR UPDATE"),
            {"device_id": device_id},
        )
        return await self.find(device_id)

    async def ensure(self, device_id: str, platform: Optional[str]) -> None:
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.linked_devices AS d (device_id, platform, anon_traffic_bytes)
                VALUES (:device_id, :platform, 0)
                ON CONFLICT (device_id) DO UPDATE
                   SET platform = EXCLUDED.platform, updated_at = now()
                 WHERE EXCLUDED.platform IS NOT NULL
                   AND EXCLUDED.platform IS DISTINCT FROM d.platform
            """),
            {"device_id": device_id, "platform": platform},
        )

    async def bind(self, data: BindDeviceDto) -> None:
        # the panel has no uuids any more: an old one stays only with its own user
        await self._session.execute(
            text("""
                UPDATE tobevpn.linked_devices
                   SET panel_user_uuid = CASE WHEN panel_user_id = :panel_user_id
                                              THEN panel_user_uuid END,
                       panel_user_id = :panel_user_id, short_uuid = :short_uuid,
                       device_name = :device_name, device_type = :device_type,
                       platform = :platform, updated_at = now()
                 WHERE device_id = :device_id
            """),
            {
                "device_id": data.device_id,
                "panel_user_id": data.panel_user_id,
                "short_uuid": data.short_uuid,
                "device_name": data.device_name,
                "device_type": data.device_type,
                "platform": data.platform,
            },
        )

    async def link(
        self, device_id: str, *, telegram_id: int, panel_user_id: int, short_uuid: str
    ) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.linked_devices
                   SET telegram_id = :telegram_id,
                       panel_user_uuid = CASE WHEN panel_user_id = :panel_user_id
                                              THEN panel_user_uuid END,
                       panel_user_id = :panel_user_id, short_uuid = :short_uuid,
                       updated_at = now()
                 WHERE device_id = :device_id
            """),
            {
                "device_id": device_id,
                "telegram_id": telegram_id,
                "panel_user_id": panel_user_id,
                "short_uuid": short_uuid,
            },
        )

    async def count_linked(self, telegram_id: int, *, except_device_id: str) -> int:
        count = await self._session.scalar(
            text("""
                SELECT count(*) FROM tobevpn.linked_devices
                 WHERE telegram_id = :telegram_id AND device_id <> :except_device_id
            """),
            {"telegram_id": telegram_id, "except_device_id": except_device_id},
        )
        return count or 0

    async def add_saved_traffic(self, device_id: str, used_bytes: int) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.linked_devices
                   SET anon_traffic_bytes = COALESCE(anon_traffic_bytes, 0) + :used_bytes,
                       updated_at = now()
                 WHERE device_id = :device_id
            """),
            {"device_id": device_id, "used_bytes": used_bytes},
        )

    async def move_account(
        self,
        telegram_id: int,
        *,
        panel_user_id: int,
        short_uuid: str,
        except_device_id: Optional[str] = None,
    ) -> int:
        """Points the account's devices at this link; returns how many had another one."""
        result = await self._session.execute(
            text("""
                UPDATE tobevpn.linked_devices
                   SET panel_user_uuid = CASE WHEN panel_user_id = :panel_user_id
                                              THEN panel_user_uuid END,
                       panel_user_id = :panel_user_id, short_uuid = :short_uuid,
                       updated_at = now()
                 WHERE telegram_id = :telegram_id
                   AND device_id IS DISTINCT FROM CAST(:except_device_id AS text)
                   AND (panel_user_id, short_uuid)
                       IS DISTINCT FROM (CAST(:panel_user_id AS bigint), CAST(:short_uuid AS text))
                RETURNING id
            """),
            {
                "telegram_id": telegram_id,
                "panel_user_id": panel_user_id,
                "short_uuid": short_uuid,
                "except_device_id": except_device_id,
            },
        )
        return len(result.all())

    async def unlink(self, device_id: str) -> None:
        await self._session.execute(
            text("""
                UPDATE tobevpn.linked_devices
                   SET telegram_id = NULL, panel_user_uuid = NULL, panel_user_id = NULL,
                       short_uuid = NULL, updated_at = now()
                 WHERE device_id = :device_id
            """),
            {"device_id": device_id},
        )

    def _to_dto(self, row: RowMapping) -> LinkedDeviceDto:
        return LinkedDeviceDto.model_validate(dict(row))

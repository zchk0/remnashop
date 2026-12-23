from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import (
    BootstrapDeviceDto,
    IssuedDeviceSessionDto,
    OpenDeviceSessionDto,
)
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.session_tokens import (
    ACCESS_LIFETIME,
    REFRESH_LIFETIME,
    issued_session,
    new_tokens,
    token_digest,
)


class BootstrapDeviceUseCase:
    """No actor yet: an installation asks for its first tokens, or for new ones after a loss."""

    def __init__(
        self,
        sessions: DeviceSessionRepository,
        linked_devices: LinkedDeviceRepository,
        uow: UnitOfWork,
    ) -> None:
        self._sessions = sessions
        self._linked_devices = linked_devices
        self._uow = uow

    async def execute(self, data: BootstrapDeviceDto) -> IssuedDeviceSessionDto:
        tokens, now = new_tokens(), datetime_now()
        integrity = data.integrity_token.get_secret_value() if data.integrity_token else ""
        async with self._uow:
            await self._linked_devices.ensure(data.device_id, data.platform or None)
            await self._sessions.open(
                OpenDeviceSessionDto(
                    device_id=data.device_id,
                    access_hash=token_digest(tokens.access_token.get_secret_value()),
                    refresh_hash=token_digest(tokens.refresh_token.get_secret_value()),
                    access_expires_at=now + ACCESS_LIFETIME,
                    refresh_expires_at=now + REFRESH_LIFETIME,
                    platform=data.platform or None,
                    integrity_hash=token_digest(integrity) if integrity else None,
                    now=now,
                )
            )
            device = await self._linked_devices.find(data.device_id)
        return issued_session(tokens, device)

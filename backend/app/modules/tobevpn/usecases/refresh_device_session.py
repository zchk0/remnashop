from pydantic import SecretStr

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import IssuedDeviceSessionDto, RotateDeviceSessionDto
from app.modules.tobevpn.exceptions import RefreshTokenInvalidError
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.session_tokens import (
    ACCESS_LIFETIME,
    REFRESH_LIFETIME,
    issued_session,
    new_tokens,
    token_digest,
)


class RefreshDeviceSessionUseCase:
    """No actor: the access token has expired by now, the refresh one identifies the device."""

    def __init__(
        self,
        sessions: DeviceSessionRepository,
        linked_devices: LinkedDeviceRepository,
        uow: UnitOfWork,
    ) -> None:
        self._sessions = sessions
        self._linked_devices = linked_devices
        self._uow = uow

    async def execute(self, refresh_token: SecretStr) -> IssuedDeviceSessionDto:
        tokens, now = new_tokens(), datetime_now()
        async with self._uow:
            device_id = await self._sessions.rotate(
                RotateDeviceSessionDto(
                    used_hash=token_digest(refresh_token.get_secret_value()),
                    access_hash=token_digest(tokens.access_token.get_secret_value()),
                    refresh_hash=token_digest(tokens.refresh_token.get_secret_value()),
                    access_expires_at=now + ACCESS_LIFETIME,
                    refresh_expires_at=now + REFRESH_LIFETIME,
                    now=now,
                )
            )
            if device_id is None:
                raise RefreshTokenInvalidError
            device = await self._linked_devices.find(device_id)
        return issued_session(tokens, device)

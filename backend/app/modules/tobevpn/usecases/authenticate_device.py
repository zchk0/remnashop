from typing import Optional

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.repository import DeviceSessionRepository


class AuthenticateDeviceUseCase:
    """No actor yet: the token is what identifies the device."""

    def __init__(self, sessions: DeviceSessionRepository, uow: UnitOfWork) -> None:
        self._sessions = sessions
        self._uow = uow

    async def execute(self, access_token: str) -> Optional[DeviceSessionDto]:
        async with self._uow:
            return await self._sessions.find_active(access_token)

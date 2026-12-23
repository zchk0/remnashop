from typing import Optional

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import DeviceSignInRequestDto
from app.modules.tobevpn.sign_in_repository import DeviceSignInRepository


class GetDeviceSignInUseCase:
    """No session: the token itself is the secret of whoever asked."""

    def __init__(self, sign_ins: DeviceSignInRepository, uow: UnitOfWork) -> None:
        self._sign_ins = sign_ins
        self._uow = uow

    async def execute(self, token: str) -> Optional[DeviceSignInRequestDto]:
        async with self._uow:
            return await self._sign_ins.find(token)

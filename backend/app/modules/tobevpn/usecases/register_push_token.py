from typing import Final

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import RegisterPushTokenDto
from app.modules.tobevpn.exceptions import (
    AndroidSessionRequiredError,
    DeviceSessionChangedError,
    InvalidPushTokenError,
)
from app.modules.tobevpn.push_repository import DevicePushRepository

_PUSH_PLATFORM: Final[str] = "android"


class RegisterPushTokenUseCase:
    def __init__(self, pushes: DevicePushRepository, uow: UnitOfWork) -> None:
        self._pushes = pushes
        self._uow = uow

    async def execute(self, data: RegisterPushTokenDto) -> None:
        if data.session.platform != _PUSH_PLATFORM:
            raise AndroidSessionRequiredError
        token = data.token.get_secret_value()
        if not (token.isascii() and token.isprintable()) or " " in token:
            raise InvalidPushTokenError
        async with self._uow:
            registered = await self._pushes.register_token(
                data.session.device_id, data.session.session_id, token
            )
            if not registered:
                # raised inside, so the token stays with the device that had it
                raise DeviceSessionChangedError

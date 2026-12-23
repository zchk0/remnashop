from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.sign_in_codes import new_pairing_code
from app.modules.tobevpn.sign_in_repository import TvPairingRepository


class CreateTvPairingUseCase:
    def __init__(self, pairings: TvPairingRepository, uow: UnitOfWork) -> None:
        self._pairings = pairings
        self._uow = uow

    async def execute(self, session: DeviceSessionDto) -> str:
        code = new_pairing_code()
        async with self._uow:
            await self._pairings.create(
                code, device_id=session.device_id, session_id=session.session_id
            )
        return code

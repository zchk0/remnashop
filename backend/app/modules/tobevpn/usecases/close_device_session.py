from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.repository import DeviceSessionRepository


class CloseDeviceSessionUseCase:
    def __init__(self, sessions: DeviceSessionRepository, uow: UnitOfWork) -> None:
        self._sessions = sessions
        self._uow = uow

    async def execute(self, session: DeviceSessionDto) -> None:
        async with self._uow:
            # a sign-in that has replaced this session meanwhile stays
            await self._sessions.revoke(
                session.device_id, datetime_now(), session_id=session.session_id
            )

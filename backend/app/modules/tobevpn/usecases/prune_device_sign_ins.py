from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.sign_in_codes import PAIRING_KEPT_FOR, SIGN_IN_LIFETIME
from app.modules.tobevpn.sign_in_repository import DeviceSignInRepository, TvPairingRepository


class PruneDeviceSignInsUseCase(UseCase[None, int]):
    """Unanswered sign-ins, old TV codes and sessions nobody can refresh any more."""

    required_permission = None

    def __init__(
        self,
        sign_ins: DeviceSignInRepository,
        pairings: TvPairingRepository,
        sessions: DeviceSessionRepository,
        uow: UnitOfWork,
    ) -> None:
        self._sign_ins = sign_ins
        self._pairings = pairings
        self._sessions = sessions
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> int:
        now = datetime_now()
        async with self._uow:
            tokens = await self._sign_ins.delete_unanswered(now - SIGN_IN_LIFETIME)
            codes = await self._pairings.delete_old(now - PAIRING_KEPT_FOR)
            sessions = await self._sessions.delete_expired(now)
        if tokens or codes or sessions:
            logger.info(f"Pruned {tokens} app sign-ins, {codes} TV codes, {sessions} sessions")
        return tokens + codes + sessions

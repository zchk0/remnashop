from loguru import logger

from app.core.actor import Actor
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.broadcasts.copying import BroadcastCopier
from app.modules.broadcasts.dto import BroadcastDto
from app.modules.broadcasts.fork_broadcasts import require_safe_campaign
from app.modules.broadcasts.repository import BroadcastRepository


class DuplicateBroadcastUseCase(UseCase[int, BroadcastDto]):
    required_permission = Permission.BROADCASTS_DUPLICATE

    def __init__(self, broadcast_repository: BroadcastRepository, copier: BroadcastCopier) -> None:
        self._broadcast_repository = broadcast_repository
        self._copier = copier

    async def _execute(self, actor: Actor, data: int) -> BroadcastDto:
        copy = await self._copier.copy(actor, data, "duplicate", self._prepare)
        logger.info(f"{actor.log} Duplicated broadcast '{data}' as '{copy.id}'")
        return copy

    async def _prepare(self, source: BroadcastDto) -> None:
        await require_safe_campaign(self._broadcast_repository, source)

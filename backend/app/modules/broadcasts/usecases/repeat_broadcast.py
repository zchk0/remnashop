from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.enums import BroadcastStatus
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.broadcasts.copying import BroadcastCopier
from app.modules.broadcasts.dto import BroadcastAppAudience, BroadcastDto, RepeatDraftDto
from app.modules.broadcasts.fork_broadcasts import find_imported_campaign
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.validation import assert_recipients_known

_FINISHED: Final[frozenset[BroadcastStatus]] = frozenset(
    {BroadcastStatus.COMPLETED, BroadcastStatus.CANCELED, BroadcastStatus.FAILED}
)


class RepeatBroadcastUseCase(UseCase[int, BroadcastDto]):
    """A draft of the same message for those of the audience who haven't got it."""

    required_permission = Permission.BROADCASTS_REPEAT

    def __init__(self, broadcast_repository: BroadcastRepository, copier: BroadcastCopier) -> None:
        self._broadcast_repository = broadcast_repository
        self._copier = copier

    async def _execute(self, actor: Actor, data: int) -> BroadcastDto:
        draft = await self._copier.copy(actor, data, "repeat", self._prepare)
        logger.info(f"{actor.log} Repeated broadcast '{data}' as draft '{draft.id}'")
        return draft

    async def _prepare(self, source: BroadcastDto) -> RepeatDraftDto:
        if (
            source.status not in _FINISHED
            # installations without a customer leave no recipients to exclude
            or source.audience.app_audience is not BroadcastAppAudience.CUSTOMERS
        ):
            raise ConflictError(
                f"Broadcast '{source.id}' can't be repeated",
                code=ErrorCode.BROADCAST_INVALID_STATUS,
            )
        imported = await find_imported_campaign(self._broadcast_repository, source.id)
        campaign_id = imported.first_broadcast_id if imported else source.campaign_id
        await assert_recipients_known(self._broadcast_repository, campaign_id)
        audience = imported.audience if imported else source.audience
        return RepeatDraftDto(
            audience=audience.model_copy(update={"exclude_broadcast_id": campaign_id}),
            media_type=imported.media_type if imported else None,
            media_file_id=imported.media_file_id if imported else None,
        )

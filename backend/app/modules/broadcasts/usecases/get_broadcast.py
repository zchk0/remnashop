from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.broadcasts.dto import BroadcastDto
from app.modules.broadcasts.ports import AppAnnouncements
from app.modules.broadcasts.recipient_repository import BroadcastRecipientRepository
from app.modules.broadcasts.repository import BroadcastRepository


class GetBroadcastUseCase(UseCase[int, BroadcastDto]):
    required_permission = Permission.BROADCASTS_DETAIL_VIEW

    def __init__(
        self,
        broadcast_repository: BroadcastRepository,
        recipient_repository: BroadcastRecipientRepository,
        uow: UnitOfWork,
        app_announcements: AppAnnouncements,
    ) -> None:
        self._broadcast_repository = broadcast_repository
        self._recipient_repository = recipient_repository
        self._uow = uow
        self._app_announcements = app_announcements

    async def _execute(self, actor: Actor, data: int) -> BroadcastDto:
        async with self._uow:
            broadcast = await self._broadcast_repository.get_by_id(data)
            if broadcast.sends_app:
                reads = await self._app_announcements.count_reads(data)
                return broadcast.model_copy(
                    update={
                        "app_read_count": reads,
                        "recallable_count": 0 if reads is None else broadcast.sent_count,
                    }
                )
            left = await self._recipient_repository.count_recallable(data)
        return broadcast.model_copy(update={"recallable_count": left})

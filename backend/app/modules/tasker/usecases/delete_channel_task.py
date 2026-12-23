from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tasker.events import ChannelTaskChangedEvent
from app.modules.tasker.repository import ChannelTaskRepository


class DeleteChannelTaskUseCase(UseCase[int, None]):
    required_permission = Permission.TASKER_TASKS_DELETE

    def __init__(
        self,
        task_repository: ChannelTaskRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._task_repository = task_repository
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: int) -> None:
        async with self._uow:
            task = await self._task_repository.get_by_id_for_update(data)
            await self._task_repository.mark_deleted(task.id)
            await self._event_publisher.publish(
                ChannelTaskChangedEvent(
                    actor=actor, action="delete", task_id=task.id, title=task.title
                )
            )
        logger.info(f"{actor.log} Deleted task '{data}'")

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import ChannelTaskDto
from app.modules.tasker.events import ChannelTaskChangedEvent
from app.modules.tasker.repository import ChannelTaskRepository


class ResetTaskCompletionsUseCase(UseCase[int, ChannelTaskDto]):
    """Forgets who completed the task: everyone may do it and be rewarded again."""

    required_permission = Permission.TASKER_COMPLETIONS_RESET

    def __init__(
        self,
        task_repository: ChannelTaskRepository,
        claims: TaskClaimRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._task_repository = task_repository
        self._claims = claims
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: int) -> ChannelTaskDto:
        async with self._uow:
            task = await self._task_repository.get_by_id_for_update(data)
            await self._claims.delete_completed(task.id)
            await self._event_publisher.publish(
                ChannelTaskChangedEvent(
                    actor=actor, action="reset_completions", task_id=task.id, title=task.title
                )
            )
            task = await self._task_repository.get_by_id(data)
        logger.info(f"{actor.log} Reset completions of task '{data}'")
        return task

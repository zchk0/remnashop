from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tasker.dto import ChannelTaskDto
from app.modules.tasker.repository import ChannelTaskRepository


class ListChannelTasksUseCase(UseCase[None, list[ChannelTaskDto]]):
    required_permission = Permission.TASKER_TASKS_VIEW

    def __init__(self, task_repository: ChannelTaskRepository, uow: UnitOfWork) -> None:
        self._task_repository = task_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> list[ChannelTaskDto]:
        async with self._uow:
            return await self._task_repository.list_all()

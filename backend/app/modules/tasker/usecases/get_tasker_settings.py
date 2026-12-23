from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tasker.dto import TaskerSettingsDto
from app.modules.tasker.repository import TaskerSettingsRepository


class GetTaskerSettingsUseCase(UseCase[None, TaskerSettingsDto]):
    required_permission = Permission.TASKER_SETTINGS_VIEW

    def __init__(self, settings_repository: TaskerSettingsRepository, uow: UnitOfWork) -> None:
        self._settings_repository = settings_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> TaskerSettingsDto:
        async with self._uow:
            return await self._settings_repository.get()

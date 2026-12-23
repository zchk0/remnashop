from dataclasses import fields
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.events import changed_fields
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tasker.dto import TaskerSettingsDto, UpdateTaskerSettingsDto
from app.modules.tasker.events import TaskerSettingsChangedEvent
from app.modules.tasker.repository import TaskerSettingsRepository

_FIELDS: Final[tuple[str, ...]] = tuple(
    field.name for field in fields(UpdateTaskerSettingsDto) if field.name != "cleared"
)


class UpdateTaskerSettingsUseCase(UseCase[UpdateTaskerSettingsDto, TaskerSettingsDto]):
    required_permission = Permission.TASKER_SETTINGS_UPDATE

    def __init__(
        self,
        settings_repository: TaskerSettingsRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._settings_repository = settings_repository
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: UpdateTaskerSettingsDto) -> TaskerSettingsDto:
        sent = {name: getattr(data, name) for name in _FIELDS}
        changes = {name: value for name, value in sent.items() if value is not None}
        async with self._uow:
            before = await self._settings_repository.get_for_update()
            settings = before.model_copy(update=changes | dict.fromkeys(data.cleared))
            await self._settings_repository.save(settings)
            await self._event_publisher.publish(
                TaskerSettingsChangedEvent(
                    actor=actor, changed_fields=changed_fields(before, settings, _FIELDS)
                )
            )
        logger.info(f"{actor.log} Updated tasker settings")
        return settings

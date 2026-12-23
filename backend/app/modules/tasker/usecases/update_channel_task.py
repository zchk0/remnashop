from dataclasses import fields
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.events import changed_fields
from app.core.exceptions import ConflictError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.settings import SettingsRepository
from app.modules.tasker.channel import assert_bot_admin
from app.modules.tasker.dto import ChannelTaskDto, UpdateChannelTaskDto
from app.modules.tasker.events import ChannelTaskChangedEvent
from app.modules.tasker.repository import ChannelTaskRepository
from app.modules.tasker.rules import ChannelTaskRules

_EDITABLE_FIELDS: Final[tuple[str, ...]] = tuple(
    field.name for field in fields(UpdateChannelTaskDto) if field.name not in ("task_id", "cleared")
)


def _apply(task: ChannelTaskDto, data: UpdateChannelTaskDto) -> ChannelTaskDto:
    sent = {name: getattr(data, name) for name in _EDITABLE_FIELDS}
    changes = {name: value for name, value in sent.items() if value is not None}
    return task.model_copy(update=changes | dict.fromkeys(data.cleared))


class UpdateChannelTaskUseCase(UseCase[UpdateChannelTaskDto, ChannelTaskDto]):
    required_permission = Permission.TASKER_TASKS_UPDATE

    def __init__(
        self,
        task_repository: ChannelTaskRepository,
        settings_repository: SettingsRepository,
        rules: ChannelTaskRules,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._task_repository = task_repository
        self._settings_repository = settings_repository
        self._rules = rules
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: UpdateChannelTaskDto) -> ChannelTaskDto:
        async with self._uow:
            before = await self._task_repository.get_by_id(data.task_id)
            wanted = _apply(before, data)
            bot = await self._settings_repository.get_bot_settings()
        if wanted.channel_id != before.channel_id or (wanted.is_active and not before.is_active):
            await assert_bot_admin(bot, wanted.channel_id)

        async with self._uow:
            before = await self._task_repository.get_by_id_for_update(data.task_id)
            wanted = _apply(before, data)
            if wanted.channel_id != before.channel_id and before.claims_count:
                raise ConflictError(
                    "Rewards for this channel are given already: create a new task",
                    code=ErrorCode.CHANNEL_TASK_CHANNEL_LOCKED,
                )
            # a task the old service saved half-filled can still be renamed or left off
            if wanted.is_active or data.is_active is None:
                await self._rules.assert_valid(wanted)
            task = await self._task_repository.save(wanted)
            await self._event_publisher.publish(
                ChannelTaskChangedEvent(
                    actor=actor,
                    action="update",
                    task_id=task.id,
                    title=task.title,
                    changed_fields=changed_fields(before, task, _EDITABLE_FIELDS),
                )
            )
        logger.info(f"{actor.log} Updated task '{task.id}'")
        return task

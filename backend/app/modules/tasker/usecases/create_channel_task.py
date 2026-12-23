from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.settings import SettingsRepository
from app.modules.tasker.channel import assert_bot_admin
from app.modules.tasker.dto import ChannelTaskDto, CreateChannelTaskDto
from app.modules.tasker.events import ChannelTaskChangedEvent
from app.modules.tasker.repository import ChannelTaskRepository
from app.modules.tasker.rules import ChannelTaskRules


class CreateChannelTaskUseCase(UseCase[CreateChannelTaskDto, ChannelTaskDto]):
    required_permission = Permission.TASKER_TASKS_CREATE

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

    async def _execute(self, actor: Actor, data: CreateChannelTaskDto) -> ChannelTaskDto:
        async with self._uow:
            await self._rules.assert_valid(data)
            bot = await self._settings_repository.get_bot_settings()
        await assert_bot_admin(bot, data.channel_id)
        async with self._uow:
            task = await self._task_repository.create(data)
            await self._event_publisher.publish(
                ChannelTaskChangedEvent(
                    actor=actor, action="create", task_id=task.id, title=task.title
                )
            )
        logger.info(f"{actor.log} Created task '{task.id}'")
        return task

from datetime import timedelta

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission, PermissionPolicy
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now, day_start
from app.modules.settings import SettingsRepository
from app.modules.tasker.dto import TaskerSummaryDto
from app.modules.tasker.repository import ChannelTaskRepository


class GetTaskerSummaryUseCase(UseCase[None, TaskerSummaryDto]):
    required_permission = Permission.TASKER_SUMMARY_VIEW

    def __init__(
        self,
        task_repository: ChannelTaskRepository,
        settings_repository: SettingsRepository,
        uow: UnitOfWork,
    ) -> None:
        self._task_repository = task_repository
        self._settings_repository = settings_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> TaskerSummaryDto:
        sees_staff = PermissionPolicy.has_permission(actor, Permission.ADMINS_MANAGE)
        async with self._uow:
            zone = (await self._settings_repository.get_shop_settings()).zone
            today = day_start(datetime_now(), zone)
            return await self._task_repository.get_summary(
                day_start=today,
                week_start=day_start(today - timedelta(days=today.weekday()), zone),
                month_start=today.replace(day=1),
                # as many as the list of unfinished rewards shows
                hide_staff_from=None if sees_staff else actor.id,
            )

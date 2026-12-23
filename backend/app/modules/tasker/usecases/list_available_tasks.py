from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.subscriptions import SubscriptionRepository
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import AvailableTasksDto
from app.modules.tasker.repository import ChannelTaskRepository, TaskerSettingsRepository
from app.modules.tasker.reward import available_tasks
from app.modules.users import UserDto


class ListAvailableTasksUseCase(UseCase[None, AvailableTasksDto, UserDto]):
    required_permission = Permission.PUBLIC

    def __init__(
        self,
        settings_repository: TaskerSettingsRepository,
        task_repository: ChannelTaskRepository,
        claims: TaskClaimRepository,
        subscription_repository: SubscriptionRepository,
        uow: UnitOfWork,
    ) -> None:
        self._settings_repository = settings_repository
        self._task_repository = task_repository
        self._claims = claims
        self._subscription_repository = subscription_repository
        self._uow = uow

    async def _execute(self, actor: UserDto, data: None) -> AvailableTasksDto:
        async with self._uow:
            settings = await self._settings_repository.get()
            if not settings.allows(actor):
                return AvailableTasksDto(settings=settings)
            subscription_id = await self._task_repository.find_current_subscription_id(actor.id)
            subscription = (
                await self._subscription_repository.get_by_id(subscription_id)
                if subscription_id is not None
                else None
            )
            tasks = available_tasks(
                settings,
                actor,
                await self._task_repository.list_all(),
                await self._claims.list_by_user(actor.id),
                subscription,
            )
        return AvailableTasksDto(
            settings=settings,
            is_allowed=True,
            has_subscription=subscription is not None,
            tasks=tuple(tasks),
        )

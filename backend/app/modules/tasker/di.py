from dishka import Provider, Scope, provide, provide_all

from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.repository import ChannelTaskRepository, TaskerSettingsRepository
from app.modules.tasker.rules import ChannelTaskRules
from app.modules.tasker.settlement import TaskRewardSettlement
from app.modules.tasker.usecases import (
    ClaimTaskRewardUseCase,
    CloseTaskClaimUseCase,
    CreateChannelTaskUseCase,
    DeleteChannelTaskUseCase,
    GetChannelTaskUseCase,
    GetTaskerSettingsUseCase,
    GetTaskerSummaryUseCase,
    ListAvailableTasksUseCase,
    ListChannelTasksUseCase,
    ListTaskClaimsUseCase,
    LookupTaskChannelUseCase,
    ResetTaskCompletionsUseCase,
    ResumeTaskRewardsUseCase,
    RetryTaskClaimUseCase,
    UpdateChannelTaskUseCase,
    UpdateTaskerSettingsUseCase,
)


class TaskerProvider(Provider):
    scope = Scope.REQUEST

    repositories = provide_all(ChannelTaskRepository, TaskClaimRepository, TaskerSettingsRepository)
    channel_task_rules = provide(ChannelTaskRules)
    task_reward_settlement = provide(TaskRewardSettlement)
    use_cases = provide_all(
        ClaimTaskRewardUseCase,
        CloseTaskClaimUseCase,
        CreateChannelTaskUseCase,
        DeleteChannelTaskUseCase,
        GetChannelTaskUseCase,
        GetTaskerSettingsUseCase,
        GetTaskerSummaryUseCase,
        ListAvailableTasksUseCase,
        ListChannelTasksUseCase,
        ListTaskClaimsUseCase,
        LookupTaskChannelUseCase,
        ResetTaskCompletionsUseCase,
        ResumeTaskRewardsUseCase,
        RetryTaskClaimUseCase,
        UpdateChannelTaskUseCase,
        UpdateTaskerSettingsUseCase,
    )


def get_tasker_providers() -> list[Provider]:
    return [TaskerProvider()]

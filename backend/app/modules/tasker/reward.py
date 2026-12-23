from typing import Optional

from app.modules.subscriptions import SubscriptionDto
from app.modules.tasker.dto import (
    AvailableTaskDto,
    ChannelTaskDto,
    TaskClaimDto,
    TaskClaimOutcome,
    TaskerSettingsDto,
    TaskRewardDto,
)
from app.modules.tasker.exceptions import TaskRefusedError
from app.modules.users import UserDto


def reward_for(task: ChannelTaskDto, subscription: Optional[SubscriptionDto]) -> TaskRewardDto:
    days, plan_id = task.days, None
    if subscription is None:
        plan_id = task.plan_id if days else None
    elif subscription.is_trial and task.trial_plan_id is not None and days:
        days, plan_id = task.trial_days or days, task.trial_plan_id
    return TaskRewardDto(
        days=days,
        plan_id=plan_id,
        subscription_id=subscription.id if subscription is not None else None,
        reset_traffic=task.reset_traffic,
        discount=task.discount,
    )


def is_eligible(task: ChannelTaskDto, subscription: Optional[SubscriptionDto]) -> bool:
    if not (task.days or task.reset_traffic or task.discount):
        return False
    if subscription is None and (task.days or task.reset_traffic):
        return bool(task.days and task.plan_id)
    return True


def assert_open(
    task: ChannelTaskDto,
    claims: list[TaskClaimDto],
    subscription: Optional[SubscriptionDto],
) -> None:
    """The customer may start this task: no reward for it yet and none unfinished."""
    if any(claim.task_id == task.id and claim.is_completed for claim in claims):
        raise TaskRefusedError(TaskClaimOutcome.ALREADY_CLAIMED)
    if any(claim.task_id == task.id for claim in claims):
        # another press has just reserved it
        raise TaskRefusedError(TaskClaimOutcome.DELAYED)
    if any(not claim.is_completed for claim in claims):
        raise TaskRefusedError(TaskClaimOutcome.FINISH_PENDING)
    if not task.is_active:
        raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE)
    if task.is_full:
        raise TaskRefusedError(TaskClaimOutcome.FULL)
    if not is_eligible(task, subscription):
        raise TaskRefusedError(TaskClaimOutcome.SUBSCRIPTION_REQUIRED)


def available_tasks(
    settings: TaskerSettingsDto,
    user: UserDto,
    tasks: list[ChannelTaskDto],
    claims: list[TaskClaimDto],
    subscription: Optional[SubscriptionDto],
) -> list[AvailableTaskDto]:
    """The tasks a customer sees. `tobevpn.broadcast_task_audience` answers the same question
    for a whole broadcast: change them together."""
    if not settings.allows(user):
        return []
    claimed = {claim.task_id for claim in claims}
    # one started stays listed after the task is switched off or deleted
    unfinished = [
        AvailableTaskDto(
            id=claim.task_id,
            title=claim.task.title,
            channel_url=claim.task.channel_url,
            reward=claim.reward or TaskRewardDto(),
        )
        for claim in claims
        if not claim.is_completed
    ]
    return unfinished + [
        AvailableTaskDto(
            id=task.id,
            title=task.title,
            channel_url=task.channel_url,
            reward=reward_for(task, subscription),
        )
        for task in tasks
        if task.id not in claimed
        and task.is_active
        and not task.is_full
        and is_eligible(task, subscription)
    ]

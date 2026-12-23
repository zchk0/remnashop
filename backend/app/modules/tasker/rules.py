from typing import Union

from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, ValidationError
from app.modules.plans import PlanRepository
from app.modules.tasker.dto import CHANNEL_URL_PREFIX, ChannelTaskDto, CreateChannelTaskDto


class ChannelTaskRules:
    """What a saved task must satisfy. Called inside the caller's transaction."""

    def __init__(self, plan_repository: PlanRepository) -> None:
        self._plan_repository = plan_repository

    async def assert_valid(self, task: Union[ChannelTaskDto, CreateChannelTaskDto]) -> None:
        path = task.channel_url.removeprefix(CHANNEL_URL_PREFIX)
        if task.channel_id >= 0 or path == task.channel_url or not path.strip("/"):
            raise ValidationError(
                "A channel id and its t.me link are required",
                code=ErrorCode.CHANNEL_TASK_CHANNEL_INVALID,
            )
        if not (task.days or task.discount or task.reset_traffic):
            raise ValidationError(
                "The task gives nothing", code=ErrorCode.CHANNEL_TASK_REWARD_REQUIRED
            )
        if task.trial_plan_id is not None and not task.days:
            raise ValidationError(
                "Replacing a trial takes a reward in days",
                code=ErrorCode.CHANNEL_TASK_TRIAL_NEEDS_DAYS,
            )
        for plan_id in (task.plan_id, task.trial_plan_id):
            if plan_id is not None:
                await self._assert_plan(plan_id)

    async def _assert_plan(self, plan_id: int) -> None:
        try:
            plan = await self._plan_repository.get_by_id(plan_id)
        except NotFoundError as error:
            # a bad body, not a missing route
            raise ValidationError(str(error), code=error.code) from error
        if plan.is_trial:
            raise ValidationError(
                "A trial plan can't be a reward", code=ErrorCode.CHANNEL_TASK_PLAN_INVALID
            )

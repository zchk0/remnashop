from typing import Final

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from app.core.broker import broker
from app.core.utils.lock import cron_lock
from app.modules.tasker.usecases import ResumeTaskRewardsUseCase

# longer than one run: 45 seconds of claiming, then one attempt of up to a minute
_LOCK_TTL_S: Final[int] = 150


@broker.task(schedule=[{"cron": "*/1 * * * *"}])
@inject(patch_module=True)
async def resume_task_rewards_task(
    use_case: FromDishka[ResumeTaskRewardsUseCase], redis: FromDishka[Redis]
) -> None:
    async with cron_lock(redis, "resume_task_rewards", ttl_seconds=_LOCK_TTL_S) as acquired:
        if acquired:
            await use_case.system()

from dataclasses import dataclass
from typing import Final, Optional

from app.core.db.uow import UnitOfWork
from app.core.exceptions import NotFoundError
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.plans import PlanRepository
from app.modules.settings import SettingsRepository
from app.modules.subscriptions import PanelTrafficUsage, SubscriptionDto, SubscriptionRepository
from app.modules.tasker.channel import is_task_channel_member
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import (
    ChannelTaskDto,
    ClaimTaskRewardDto,
    CreateTaskClaimDto,
    SubscriptionBeforeDto,
    TaskClaimDto,
    TaskClaimOutcome,
    TaskRewardDto,
)
from app.modules.tasker.exceptions import TaskRefusedError
from app.modules.tasker.repository import ChannelTaskRepository, TaskerSettingsRepository
from app.modules.tasker.reward import assert_open, reward_for
from app.modules.tasker.settlement import CLAIM_LEASE, TaskRewardSettlement
from app.modules.users import UserDto, UserRepository

# the customer waits on the button; the worker finishes what didn't fit
_ANSWER_TIMEOUT_S: Final[float] = 20.0


@dataclass(frozen=True, kw_only=True)
class _Offer:
    task: ChannelTaskDto
    subscription: Optional[SubscriptionDto]
    reward: TaskRewardDto


class ClaimTaskRewardUseCase(UseCase[ClaimTaskRewardDto, TaskClaimOutcome, UserDto]):
    """Checks the channel subscription and gives the reward. A press after a failure goes on
    with the reservation it left."""

    required_permission = Permission.PUBLIC

    def __init__(
        self,
        settings_repository: TaskerSettingsRepository,
        task_repository: ChannelTaskRepository,
        claims: TaskClaimRepository,
        settlement: TaskRewardSettlement,
        subscription_repository: SubscriptionRepository,
        plan_repository: PlanRepository,
        user_repository: UserRepository,
        shop_settings_repository: SettingsRepository,
        usage: PanelTrafficUsage,
        uow: UnitOfWork,
    ) -> None:
        self._settings_repository = settings_repository
        self._task_repository = task_repository
        self._claims = claims
        self._settlement = settlement
        self._subscription_repository = subscription_repository
        self._plan_repository = plan_repository
        self._user_repository = user_repository
        self._shop_settings_repository = shop_settings_repository
        self._usage = usage
        self._uow = uow

    async def _execute(self, actor: UserDto, data: ClaimTaskRewardDto) -> TaskClaimOutcome:
        try:
            claim = await self._find_pending(actor, data.task_id)
            claim = (
                await self._take_over(claim)
                if claim is not None
                else await self._reserve(actor, data.task_id)
            )
            await self._settlement.settle(claim, actor, timeout_s=_ANSWER_TIMEOUT_S)
        except TaskRefusedError as refusal:
            return refusal.outcome
        return TaskClaimOutcome.DONE

    async def _find_pending(self, user: UserDto, task_id: int) -> Optional[TaskClaimDto]:
        async with self._uow:
            if not (await self._settings_repository.get()).allows(user):
                raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE)
            claims = await self._claims.list_by_user(user.id)
        return next(
            (claim for claim in claims if claim.task_id == task_id and not claim.is_completed), None
        )

    async def _take_over(self, claim: TaskClaimDto) -> TaskClaimDto:
        if claim.reward is None:
            raise TaskRefusedError(TaskClaimOutcome.REVIEW_REQUIRED)
        async with self._uow:
            leased = await self._claims.lease(claim.id, lease=CLAIM_LEASE)
        if leased is None:
            # another attempt is running
            raise TaskRefusedError(TaskClaimOutcome.DELAYED)
        return leased

    async def _reserve(self, user: UserDto, task_id: int) -> TaskClaimDto:
        async with self._uow:
            offer = await self._offer(user, task_id)
            bot = await self._shop_settings_repository.get_bot_settings()
        assert user.telegram_id is not None
        is_member = await is_task_channel_member(bot, offer.task.channel_id, user.telegram_id)
        if is_member is None:
            raise TaskRefusedError(TaskClaimOutcome.CHECK_FAILED)
        if not is_member:
            raise TaskRefusedError(TaskClaimOutcome.NOT_SUBSCRIBED)
        used_traffic = (
            await self._usage.used_traffic(offer.subscription)
            if offer.reward.reset_traffic and offer.subscription is not None
            else None
        )

        async with self._uow:
            # the customer's row first, then the task's: every reservation takes them in turn
            customer = await self._user_repository.find_live_for_update(user.id)
            if customer is None or customer.is_blocked:
                raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE)
            fresh = await self._offer(user, task_id, for_update=True)
            if fresh.task.channel_id != offer.task.channel_id:
                # the membership was checked in another channel
                raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE)
            return await self._claims.create(
                CreateTaskClaimDto(
                    task=fresh.task,
                    user_id=user.id,
                    reward=fresh.reward,
                    before=_before(fresh.subscription, used_traffic),
                ),
                lease=CLAIM_LEASE,
            )

    async def _offer(self, user: UserDto, task_id: int, *, for_update: bool = False) -> _Offer:
        try:
            task = await (
                self._task_repository.get_by_id_for_update(task_id)
                if for_update
                else self._task_repository.get_by_id(task_id)
            )
        except NotFoundError as error:
            raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE) from error
        subscription_id = await self._task_repository.find_current_subscription_id(user.id)
        subscription = (
            await self._subscription_repository.get_by_id(subscription_id)
            if subscription_id is not None
            else None
        )
        assert_open(task, await self._claims.list_by_user(user.id), subscription)
        reward = reward_for(task, subscription)
        if reward.plan_id is not None:
            plan = await self._plan_repository.get_by_id(reward.plan_id)
            if plan.is_trial:
                raise TaskRefusedError(TaskClaimOutcome.PLAN_UNAVAILABLE)
        return _Offer(task=task, subscription=subscription, reward=reward)


def _before(
    subscription: Optional[SubscriptionDto], used_traffic: Optional[int]
) -> SubscriptionBeforeDto:
    if subscription is None:
        return SubscriptionBeforeDto()
    return SubscriptionBeforeDto(
        expire_at=subscription.expire_at,
        plan_snapshot=subscription.plan_snapshot.to_json(),
        used_traffic=used_traffic,
    )

import asyncio
from datetime import datetime, timedelta
from typing import Final, Optional

from loguru import logger

from app.core.constants import ZERO_AMOUNT
from app.core.db.uow import UnitOfWork
from app.core.enums import Currency, PurchaseType
from app.core.error_codes import ErrorCode
from app.core.exceptions import AppError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.ports import EventPublisher
from app.modules.plans import PlanRepository
from app.modules.subscriptions import (
    PlanSnapshot,
    PurchaseIdempotencyRepository,
    PurchaseSubscriptionDto,
    PurchaseSubscriptionUseCase,
    ResetSubscriptionTrafficUseCase,
    SubscriptionDto,
    SubscriptionRepository,
)
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import TaskClaimDto, TaskClaimOutcome, TaskRewardDto
from app.modules.tasker.events import ChannelTaskCompletedEvent
from app.modules.tasker.exceptions import TaskRefusedError
from app.modules.users import UpdateUserDto, UserDto, UserRepository

# longer than any attempt: what is still leased after it was left by a dead process
CLAIM_LEASE: Final[timedelta] = timedelta(minutes=2)
_RETRY_DELAYS_S: Final[tuple[int, ...]] = (60, 120, 300, 900, 1800, 3600, 7200)
# another attempt under the same key is at it
_PASSING_CODES: Final[frozenset[ErrorCode]] = frozenset(
    {ErrorCode.PURCHASE_IN_PROGRESS, ErrorCode.PURCHASE_SUPERSEDED}
)


def _is_refusal(error: Exception) -> bool:
    return (
        isinstance(error, (ValidationError, NotFoundError, PermissionDeniedError))
        and error.code not in _PASSING_CODES
    )


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() if moment is not None else None


class TaskRewardSettlement:
    """Gives a reserved reward, once however many times it is run."""

    def __init__(
        self,
        claims: TaskClaimRepository,
        plan_repository: PlanRepository,
        subscription_repository: SubscriptionRepository,
        user_repository: UserRepository,
        purchase_idempotency: PurchaseIdempotencyRepository,
        purchase_subscription_use_case: PurchaseSubscriptionUseCase,
        reset_subscription_traffic_use_case: ResetSubscriptionTrafficUseCase,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._claims = claims
        self._plan_repository = plan_repository
        self._subscription_repository = subscription_repository
        self._user_repository = user_repository
        self._purchase_idempotency = purchase_idempotency
        self._purchase_subscription_use_case = purchase_subscription_use_case
        self._reset_subscription_traffic_use_case = reset_subscription_traffic_use_case
        self._event_publisher = event_publisher
        self._uow = uow

    async def settle(self, claim: TaskClaimDto, user: UserDto, *, timeout_s: float) -> None:
        """Raises TaskRefusedError: DELAYED while the worker goes on with the reward,
        REVIEW_REQUIRED when it won't, UNAVAILABLE with the place given back."""
        assert claim.reward is not None
        try:
            async with asyncio.timeout(timeout_s):
                subscription_id = await self._give_days(claim, claim.reward, user)
                if claim.reward.reset_traffic and not claim.reset_applied:
                    await self._reset_traffic(claim, subscription_id)
                await self._finish(claim, claim.reward, user, subscription_id)
        except Exception as error:
            if _is_refusal(error) and await self._release(claim):
                logger.info(f"{user.log} Task reward '{claim.id}' refused: {error}")
                raise TaskRefusedError(TaskClaimOutcome.UNAVAILABLE) from error
            is_retried = await self._postpone(claim, error, is_final=_is_refusal(error))
            raise TaskRefusedError(
                TaskClaimOutcome.DELAYED if is_retried else TaskClaimOutcome.REVIEW_REQUIRED
            ) from error
        logger.info(f"{user.log} Completed task '{claim.task_id}'")

    async def _give_days(
        self, claim: TaskClaimDto, reward: TaskRewardDto, user: UserDto
    ) -> Optional[int]:
        """The subscription the reward went to."""
        if claim.subscription_applied:
            return claim.applied_subscription_id
        if not reward.days:
            return reward.subscription_id
        if reward.plan_id is not None:
            given = await self._replace_plan(claim, reward.plan_id, reward.days, user)
        else:
            given = await self._extend(claim, reward, user)
        async with self._uow:
            await self._claims.mark_subscription_applied(claim.id, given.id)
        return given.id

    async def _replace_plan(
        self, claim: TaskClaimDto, plan_id: int, days: int, user: UserDto
    ) -> SubscriptionDto:
        async with self._uow:
            plan = await self._plan_repository.get_by_id(plan_id)
        return await self._purchase_subscription_use_case(
            user,
            PurchaseSubscriptionDto(
                user_id=user.id,
                plan_snapshot=PlanSnapshot.from_plan(
                    plan, price_paid=ZERO_AMOUNT, currency=Currency.USD, duration_days=days
                ),
                duration_days=days,
                price_paid=ZERO_AMOUNT,
                currency=Currency.USD,
                # takes over a live trial in place
                purchase_type=PurchaseType.NEW,
                idempotency_key=claim.reward_key,
                enforce_subscription_cap=False,
                is_order=False,
                publish_event=False,
                exact_days=True,
            ),
        )

    async def _extend(
        self, claim: TaskClaimDto, reward: TaskRewardDto, user: UserDto
    ) -> SubscriptionDto:
        assert reward.subscription_id is not None
        async with self._uow:
            target = await self._subscription_repository.get_by_id(reward.subscription_id)
        if target.is_unlimited:
            # nothing to add the days to; the rest of the reward still counts
            return target
        return await self._purchase_subscription_use_case(
            user,
            PurchaseSubscriptionDto(
                user_id=user.id,
                plan_snapshot=target.plan_snapshot,
                duration_days=reward.days,
                price_paid=ZERO_AMOUNT,
                currency=Currency.USD,
                purchase_type=PurchaseType.RENEW,
                target_subscription_id=target.id,
                idempotency_key=claim.reward_key,
                refuse_disabled_target=False,
                is_order=False,
                publish_event=False,
                exact_days=True,
                # days earned before a plan change still belong to the customer
                renew_other_plan=True,
            ),
        )

    async def _reset_traffic(self, claim: TaskClaimDto, subscription_id: Optional[int]) -> None:
        if subscription_id is None:
            raise NotFoundError("The subscription is gone", code=ErrorCode.SUBSCRIPTION_NOT_FOUND)
        # a lost answer means one more reset at worst, never a stuck reward
        await self._reset_subscription_traffic_use_case.system(subscription_id)
        async with self._uow:
            await self._claims.mark_reset_applied(claim.id)

    async def _finish(
        self,
        claim: TaskClaimDto,
        reward: TaskRewardDto,
        user: UserDto,
        subscription_id: Optional[int],
    ) -> None:
        async with self._uow:
            customer = await self._user_repository.find_live_for_update(user.id)
            if not await self._claims.complete(claim.id):
                return
            discount_before = customer.purchase_discount if customer is not None else 0
            if customer is not None:
                if reward.discount > discount_before:
                    await self._user_repository.update_fields(
                        user.id, UpdateUserDto(purchase_discount=reward.discount)
                    )
                if reward.plan_id is not None:
                    # a free subscription takes the place of the free trial
                    await self._user_repository.update_fields(
                        user.id, UpdateUserDto(is_trial_available=False)
                    )
            after = (
                await self._subscription_repository.get_by_id(subscription_id)
                if subscription_id is not None
                else None
            )
            await self._event_publisher.publish(
                ChannelTaskCompletedEvent(
                    user=customer or user,
                    task_id=claim.task_id,
                    task_title=claim.task.title,
                    channel_id=claim.task.channel_id,
                    channel_url=claim.task.channel_url,
                    days=reward.days,
                    reset_traffic=reward.reset_traffic,
                    discount=reward.discount,
                    discount_before=discount_before,
                    discount_after=max(discount_before, reward.discount),
                    subscription_id=subscription_id,
                    previous_plan_snapshot=(
                        claim.before.plan_snapshot if reward.plan_id is not None else None
                    ),
                    expire_before=_iso(claim.before.expire_at) if reward.days else None,
                    expire_after=(
                        _iso(after.expire_at) if after is not None and reward.days else None
                    ),
                    traffic_before=claim.before.used_traffic if reward.reset_traffic else None,
                )
            )

    async def _release(self, claim: TaskClaimDto) -> bool:
        """False when a part of the reward may be in already: the place stays taken then."""
        async with self._uow:
            current = await self._claims.get_by_id_for_update(claim.id)
            if (
                current.is_completed
                or current.subscription_applied
                or current.reset_applied
                or await self._purchase_idempotency.find_subscription_id(claim.reward_key)
                is not None
                or await self._purchase_idempotency.find_pending_renew_expire_at(claim.reward_key)
                is not None
            ):
                return False
            await self._claims.release(claim.id)
        return True

    async def _postpone(self, claim: TaskClaimDto, error: Exception, *, is_final: bool) -> bool:
        # the panel's own words may carry a customer's data
        reason = error.code.value if isinstance(error, AppError) else type(error).__name__
        delay: Optional[timedelta] = None
        if not is_final and claim.attempt_count <= len(_RETRY_DELAYS_S):
            delay = timedelta(seconds=_RETRY_DELAYS_S[max(claim.attempt_count, 1) - 1])
        async with self._uow:
            await self._claims.schedule_retry(claim.id, reason, delay)
        if delay is None:
            logger.error(f"Task reward '{claim.id}' needs a manual check: {reason}")
        else:
            logger.warning(f"Task reward '{claim.id}' postponed: {reason}")
        return delay is not None

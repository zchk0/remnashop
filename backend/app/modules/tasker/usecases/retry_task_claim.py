from datetime import timedelta
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.subscriptions import IDEMPOTENCY_KEY_RETENTION_DAYS
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.dto import TaskClaimOutcome
from app.modules.tasker.events import ChannelTaskClaimSettledEvent
from app.modules.tasker.exceptions import TaskRefusedError
from app.modules.tasker.settlement import CLAIM_LEASE, TaskRewardSettlement
from app.modules.users import UserRepository, assert_manageable, get_visible_target

_ATTEMPT_TIMEOUT_S: Final[float] = 30.0


class RetryTaskClaimUseCase(UseCase[int, TaskClaimOutcome]):
    required_permission = Permission.TASKER_CLAIMS_RETRY

    def __init__(
        self,
        claims: TaskClaimRepository,
        settlement: TaskRewardSettlement,
        user_repository: UserRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._claims = claims
        self._settlement = settlement
        self._user_repository = user_repository
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: int) -> TaskClaimOutcome:
        async with self._uow:
            claim = await self._claims.get_by_id_for_update(data)
            user = await get_visible_target(self._user_repository, actor, claim.user_id)
            assert_manageable(actor, user)
            if claim.is_completed:
                raise ConflictError(
                    "The reward is given already", code=ErrorCode.CHANNEL_TASK_CLAIM_COMPLETED
                )
            # past the retention nobody remembers whether the days went through
            is_forgotten = not claim.subscription_applied and (
                claim.created_at < datetime_now() - timedelta(days=IDEMPOTENCY_KEY_RETENTION_DAYS)
            )
            if claim.reward is None or is_forgotten:
                raise ConflictError(
                    "Check the customer's subscription and close this reward by hand",
                    code=ErrorCode.CHANNEL_TASK_CLAIM_NOT_RETRYABLE,
                )
            leased = await self._claims.lease(claim.id, lease=CLAIM_LEASE)
            if leased is None:
                raise ConflictError(
                    "The reward is being given right now", code=ErrorCode.CHANNEL_TASK_CLAIM_RUNNING
                )
            await self._event_publisher.publish(
                ChannelTaskClaimSettledEvent(
                    actor=actor,
                    target=user,
                    action="retry",
                    claim_id=claim.id,
                    task_id=claim.task_id,
                )
            )
        logger.info(f"{actor.log} Retried task reward '{claim.id}'")
        try:
            await self._settlement.settle(leased, user, timeout_s=_ATTEMPT_TIMEOUT_S)
        except TaskRefusedError as refusal:
            return refusal.outcome
        return TaskClaimOutcome.DONE

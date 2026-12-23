import asyncio
from contextlib import suppress
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.exceptions import TaskRefusedError
from app.modules.tasker.settlement import CLAIM_LEASE, TaskRewardSettlement
from app.modules.users import UserRepository

_ATTEMPT_TIMEOUT_S: Final[float] = 60.0
# no new attempt is started after this, so a run stays shorter than the task's lock
_RUN_BUDGET_S: Final[float] = 45.0


class ResumeTaskRewardsUseCase(UseCase[None, None]):
    """Finishes the rewards a failure or a restart left halfway."""

    required_permission = None

    def __init__(
        self,
        claims: TaskClaimRepository,
        settlement: TaskRewardSettlement,
        user_repository: UserRepository,
        uow: UnitOfWork,
    ) -> None:
        self._claims = claims
        self._settlement = settlement
        self._user_repository = user_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> None:
        loop = asyncio.get_running_loop()
        stop_at = loop.time() + _RUN_BUDGET_S
        while loop.time() < stop_at:
            async with self._uow:
                claim = await self._claims.lease_due(lease=CLAIM_LEASE)
                if claim is None:
                    return
                user = await self._user_repository.find_by_id(claim.user_id)
            # the row goes together with its customer
            assert user is not None
            logger.info(f"Resuming task reward '{claim.id}'")
            with suppress(TaskRefusedError):
                await self._settlement.settle(claim, user, timeout_s=_ATTEMPT_TIMEOUT_S)

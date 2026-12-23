import asyncio
from contextlib import suppress
from typing import Final

from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.usecase import UseCase
from app.modules.tobevpn.activation_repository import PromocodeActivationRepository
from app.modules.tobevpn.exceptions import PromocodePendingError, PromocodeRefusedError
from app.modules.tobevpn.promocode_settlement import ACTIVATION_LEASE, PromocodeSettlement
from app.modules.users import UserRepository

_ATTEMPT_TIMEOUT_S: Final[float] = 60.0
# no new attempt is started after this, so a run stays shorter than the task's lock
_RUN_BUDGET_S: Final[float] = 45.0


class ResumePromocodeActivationsUseCase(UseCase[None, None]):
    """Finishes the activations an app was told to repeat, whether or not it does."""

    required_permission = None

    def __init__(
        self,
        activations: PromocodeActivationRepository,
        settlement: PromocodeSettlement,
        user_repository: UserRepository,
        uow: UnitOfWork,
    ) -> None:
        self._activations = activations
        self._settlement = settlement
        self._user_repository = user_repository
        self._uow = uow

    async def _execute(self, actor: Actor, data: None) -> None:
        loop = asyncio.get_running_loop()
        stop_at = loop.time() + _RUN_BUDGET_S
        while loop.time() < stop_at:
            async with self._uow:
                activation = await self._activations.claim_due(lease=ACTIVATION_LEASE)
                if activation is None:
                    return
                user = await self._user_repository.find_by_id(activation.user_id)
            # the row goes together with its customer
            assert user is not None
            logger.info(f"Resuming promocode activation '{activation.id}'")
            with suppress(PromocodePendingError, PromocodeRefusedError):
                await self._settlement.settle(activation, user, timeout_s=_ATTEMPT_TIMEOUT_S)

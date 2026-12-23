from loguru import logger

from app.core.actor import Actor
from app.core.db.uow import UnitOfWork
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError
from app.core.ports import EventPublisher
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.core.utils.time import datetime_now
from app.modules.tasker.claim_repository import TaskClaimRepository
from app.modules.tasker.events import ChannelTaskClaimSettledEvent
from app.modules.users import UserRepository, assert_manageable, get_visible_target


class CloseTaskClaimUseCase(UseCase[int, None]):
    """Marks a stuck reward as given without giving anything: the admin has settled it."""

    required_permission = Permission.TASKER_CLAIMS_CLOSE

    def __init__(
        self,
        claims: TaskClaimRepository,
        user_repository: UserRepository,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._claims = claims
        self._user_repository = user_repository
        self._event_publisher = event_publisher
        self._uow = uow

    async def _execute(self, actor: Actor, data: int) -> None:
        async with self._uow:
            claim = await self._claims.get_by_id_for_update(data)
            user = await get_visible_target(self._user_repository, actor, claim.user_id)
            assert_manageable(actor, user)
            if claim.is_completed:
                raise ConflictError(
                    "The reward is given already", code=ErrorCode.CHANNEL_TASK_CLAIM_COMPLETED
                )
            if claim.is_running(datetime_now()):
                raise ConflictError(
                    "The reward is being given right now", code=ErrorCode.CHANNEL_TASK_CLAIM_RUNNING
                )
            await self._claims.complete(claim.id)
            await self._event_publisher.publish(
                ChannelTaskClaimSettledEvent(
                    actor=actor,
                    target=user,
                    action="close",
                    claim_id=claim.id,
                    task_id=claim.task_id,
                )
            )
        logger.info(f"{actor.log} Closed task reward '{claim.id}'")

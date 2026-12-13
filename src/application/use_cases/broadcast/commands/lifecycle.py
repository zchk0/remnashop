from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from loguru import logger

from src.application.common import BroadcastDispatcher, Interactor
from src.application.common.dao import BroadcastDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import BroadcastDto, MessagePayloadDto, UserDto
from src.application.use_cases.broadcast.queries.audience import (
    GetBroadcastAudienceCount,
    GetBroadcastAudienceCountDto,
)
from src.core.enums import BroadcastAudience, BroadcastChannel, BroadcastStatus
from src.core.exceptions import (
    BroadcastAudienceUnavailableError,
    BroadcastRepeatSourceNotFoundError,
)
from src.core.utils.time import datetime_now


@dataclass(frozen=True)
class StartBroadcastDto:
    audience: BroadcastAudience
    payload: MessagePayloadDto
    plan_id: Optional[int] = None
    excluded_telegram_ids: list[int] = field(default_factory=list)
    exclude_registered_older_than_days: Optional[int] = None
    source_task_id: Optional[UUID] = None
    exclude_delivered: bool = True
    channel: BroadcastChannel = BroadcastChannel.TELEGRAM
    channel_id: int | None = None
    email_subject: str | None = None
    scheduled_at: datetime | None = None
    draft_id: UUID | None = None


def _compose_broadcast(
    data: StartBroadcastDto, task_id: UUID, status: BroadcastStatus
) -> BroadcastDto:
    return BroadcastDto(
        task_id=task_id,
        campaign_id=task_id,
        status=status,
        audience=data.audience,
        payload=data.payload,
        exclude_delivered=data.exclude_delivered,
        plan_id=data.plan_id,
        excluded_telegram_ids=data.excluded_telegram_ids,
        exclude_registered_older_than_days=data.exclude_registered_older_than_days,
        channel=data.channel,
        channel_id=data.channel_id,
        email_subject=data.email_subject,
        scheduled_at=data.scheduled_at,
    )


def _validate_send(data: StartBroadcastDto) -> None:
    if data.scheduled_at is not None and (
        data.scheduled_at.utcoffset() is None or data.scheduled_at <= datetime_now()
    ):
        raise ValueError("A broadcast must be scheduled for a future time")
    if data.channel == BroadcastChannel.CHANNEL and (
        data.channel_id is None or data.channel_id >= 0
    ):
        raise BroadcastAudienceUnavailableError
    if data.channel == BroadcastChannel.EMAIL and (
        not data.email_subject
        or len(data.email_subject) > 160
        or "\n" in data.email_subject
        or "\r" in data.email_subject
        or not data.payload.i18n_kwargs.get("content")
    ):
        raise ValueError("An email requires a subject and text")
    if data.draft_id and data.source_task_id:
        raise ValueError("A draft cannot be used as a campaign repeat")


class StartBroadcast(Interactor[StartBroadcastDto, UUID]):
    required_permission = Permission.BROADCAST

    def __init__(
        self,
        uow: UnitOfWork,
        broadcast_dao: BroadcastDao,
        get_broadcast_audience_count: GetBroadcastAudienceCount,
        broadcast_dispatcher: BroadcastDispatcher,
    ) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao
        self.get_broadcast_audience_count = get_broadcast_audience_count
        self.broadcast_dispatcher = broadcast_dispatcher

    async def _execute(self, actor: UserDto, data: StartBroadcastDto) -> UUID:
        _validate_send(data)
        task_id = data.draft_id or uuid4()
        async with self.uow:
            campaign_id = await self._lock_campaign(task_id, data)
            total_count = await self.get_broadcast_audience_count.system(
                GetBroadcastAudienceCountDto(
                    data.audience,
                    data.plan_id,
                    data.excluded_telegram_ids,
                    data.exclude_registered_older_than_days,
                    campaign_id if data.exclude_delivered else None,
                    data.channel,
                    data.channel_id,
                )
            )
            if total_count <= 0:
                raise BroadcastAudienceUnavailableError

            status = BroadcastStatus.SCHEDULED if data.scheduled_at else BroadcastStatus.PROCESSING
            broadcast = replace(
                _compose_broadcast(data, task_id, status),
                total_count=total_count,
                campaign_id=campaign_id,
                scheduled_at=data.scheduled_at or datetime_now(),
            )
            if data.draft_id is None:
                broadcast = await self.broadcast_dao.create(broadcast)
            elif not await self.broadcast_dao.update_draft(broadcast):
                raise ValueError("Broadcast draft is no longer available")
            await self.uow.commit()

        if status == BroadcastStatus.PROCESSING:
            try:
                await self.broadcast_dispatcher.start(
                    broadcast,
                    data.plan_id,
                    data.excluded_telegram_ids,
                    data.exclude_registered_older_than_days,
                )
            except Exception:
                logger.exception(f"Broadcast '{task_id}' is waiting for scheduler recovery")

        logger.info(f"{actor.log} Scheduled broadcast initialization '{task_id}'")
        return task_id

    async def _lock_campaign(self, task_id: UUID, data: StartBroadcastDto) -> UUID:
        if data.source_task_id is None:
            if data.draft_id is not None:
                await self.broadcast_dao.lock_campaign_transaction(task_id)
            return task_id

        source = await self.broadcast_dao.get_by_task_id(data.source_task_id)
        if source is None or source.status in (
            BroadcastStatus.DRAFT,
            BroadcastStatus.SCHEDULED,
            BroadcastStatus.DELETED,
        ):
            raise BroadcastRepeatSourceNotFoundError
        campaign_id = source.campaign_id or source.task_id
        await self.broadcast_dao.lock_campaign_transaction(campaign_id)
        # Deletion may have completed while this repeat waited for the lock.
        source = await self.broadcast_dao.get_by_task_id(data.source_task_id)
        if source is None or source.status == BroadcastStatus.DELETED:
            raise BroadcastRepeatSourceNotFoundError
        if source.channel != data.channel:
            raise ValueError("A repeat must use the original delivery channel")
        return campaign_id


class SaveBroadcastDraft(Interactor[StartBroadcastDto, UUID]):
    required_permission = Permission.BROADCAST

    def __init__(self, uow: UnitOfWork, broadcast_dao: BroadcastDao) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao

    async def _execute(self, actor: UserDto, data: StartBroadcastDto) -> UUID:
        task_id = data.draft_id or uuid4()
        draft = _compose_broadcast(data, task_id, BroadcastStatus.DRAFT)
        async with self.uow:
            if data.draft_id is None:
                await self.broadcast_dao.create(draft)
            elif not await self.broadcast_dao.update_draft(draft):
                raise ValueError("Broadcast draft is no longer available")
            await self.uow.commit()
        return task_id


class DuplicateBroadcast(Interactor[UUID, UUID]):
    required_permission = Permission.BROADCAST

    def __init__(self, uow: UnitOfWork, broadcast_dao: BroadcastDao) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao

    async def _execute(self, actor: UserDto, data: UUID) -> UUID:
        async with self.uow:
            source = await self.broadcast_dao.get_by_task_id(data, include_messages=False)
            if source is None or source.status == BroadcastStatus.DELETED:
                raise BroadcastRepeatSourceNotFoundError
            task_id = uuid4()
            draft = replace(
                source,
                id=0,
                task_id=task_id,
                campaign_id=task_id,
                status=BroadcastStatus.DRAFT,
                total_count=0,
                success_count=0,
                failed_count=0,
                created_at=None,
                updated_at=None,
                messages=[],
                scheduled_at=None,
                channel_message_id=None,
                exclude_delivered=True,
            )
            await self.broadcast_dao.create(draft)
            await self.uow.commit()
        return task_id


class DeleteBroadcast(Interactor[UUID, None]):
    required_permission = Permission.BROADCAST

    def __init__(
        self,
        broadcast_dao: BroadcastDao,
        broadcast_dispatcher: BroadcastDispatcher,
    ) -> None:
        self.broadcast_dao = broadcast_dao
        self.broadcast_dispatcher = broadcast_dispatcher

    async def _execute(self, actor: UserDto, data: UUID) -> None:
        broadcast = await self.broadcast_dao.get_by_task_id(data)

        if not broadcast:
            logger.error(f"{actor.log} Failed to find broadcast '{data}' for deletion")
            raise ValueError(f"Broadcast '{data}' not found")

        if broadcast.status == BroadcastStatus.SCHEDULED:
            raise ValueError("Cancel a scheduled broadcast before deleting it")
        if broadcast.status == BroadcastStatus.DELETED:
            logger.warning(f"{actor.log} Broadcast '{data}' is already deleted")
            raise ValueError("Broadcast already deleted")

        # Deletion runs in the background; the task sets DELETED on completion. Do NOT
        # mark DELETED here — a failed/timed-out task must stay retryable and must not
        # falsely claim the Telegram messages were removed.
        await self.broadcast_dispatcher.delete(broadcast)

        logger.info(f"{actor.log} Scheduled background deletion for broadcast '{data}'")


class CancelBroadcast(Interactor[UUID, None]):
    required_permission = Permission.BROADCAST

    def __init__(self, uow: UnitOfWork, broadcast_dao: BroadcastDao) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao

    async def _execute(self, actor: UserDto, data: UUID) -> None:
        async with self.uow:
            if not await self.broadcast_dao.cancel_pending(data):
                raise ValueError("Broadcast is not cancelable")
            await self.broadcast_dao.recount_progress(data)
            await self.uow.commit()

        logger.info(f"{actor.log} Canceled broadcast '{data}'")


@dataclass(frozen=True)
class FinishBroadcastDto:
    task_id: UUID
    status: BroadcastStatus


class FinishBroadcast(Interactor[FinishBroadcastDto, None]):
    required_permission = None

    def __init__(self, uow: UnitOfWork, broadcast_dao: BroadcastDao) -> None:
        self.uow = uow
        self.broadcast_dao = broadcast_dao

    async def _execute(self, actor: UserDto, data: FinishBroadcastDto) -> None:
        async with self.uow:
            if data.status in (
                BroadcastStatus.COMPLETED,
                BroadcastStatus.ERROR,
                BroadcastStatus.CANCELED,
            ):
                await self.broadcast_dao.recount_progress(data.task_id)
            await self.broadcast_dao.update_status(data.task_id, data.status)
            if data.status == BroadcastStatus.DELETED:
                # The deletion worker holds the campaign lock through this commit.
                broadcast = await self.broadcast_dao.get_by_task_id(data.task_id)
                if broadcast is not None:
                    await self.broadcast_dao.clear_finished_campaign(
                        broadcast.campaign_id or broadcast.task_id
                    )
            await self.uow.commit()

        logger.info(f"Finished broadcast '{data.task_id}' with status '{data.status}'")

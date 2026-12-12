from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Optional, Protocol, runtime_checkable
from uuid import UUID

from src.application.dto import BroadcastDto, BroadcastMessageDto
from src.core.enums import BroadcastChannel, BroadcastStatus


@runtime_checkable
class BroadcastDao(Protocol):
    async def create(self, broadcast: BroadcastDto) -> BroadcastDto: ...

    async def update_draft(self, broadcast: BroadcastDto) -> bool: ...

    async def get_due(self, now: datetime) -> list[BroadcastDto]: ...

    async def activate_scheduled(self, task_id: UUID, now: datetime) -> bool: ...

    async def cancel_pending(self, task_id: UUID) -> bool: ...

    async def get_by_task_id(
        self, task_id: UUID, *, include_messages: bool = True
    ) -> Optional[BroadcastDto]: ...

    async def get_all(self, *, include_messages: bool = True) -> list[BroadcastDto]: ...

    async def get_status(self, task_id: UUID) -> BroadcastStatus | None: ...

    async def get_delivered_telegram_ids(self, campaign_id: UUID) -> list[int]: ...

    async def get_delivered_recipient_ids(
        self, campaign_id: UUID, channel: BroadcastChannel
    ) -> list[int]: ...

    async def record_delivery(
        self,
        campaign_id: UUID,
        telegram_id: int,
        *,
        broadcast_message_id: Optional[int] = None,
        message_id: Optional[int] = None,
    ) -> None: ...

    async def record_recipient_delivery(
        self,
        campaign_id: UUID,
        channel: BroadcastChannel,
        recipient_id: int,
        *,
        broadcast_message_id: int | None = None,
        task_id: UUID | None = None,
        channel_message_id: int | None = None,
    ) -> None: ...

    def lock_campaign(self, campaign_id: UUID) -> AbstractAsyncContextManager[None]: ...

    async def lock_campaign_transaction(self, campaign_id: UUID) -> None: ...

    async def clear_finished_campaign(self, campaign_id: UUID) -> None: ...

    async def update_status(self, task_id: UUID, status: BroadcastStatus) -> None: ...

    async def add_messages(
        self,
        task_id: UUID,
        messages: list[BroadcastMessageDto],
    ) -> list[BroadcastMessageDto]: ...

    async def recount_progress(self, task_id: UUID) -> None: ...

    async def update_total_count(self, task_id: UUID, total: int) -> None: ...

    async def delete_old(self, days: int = 14) -> int: ...

    async def bulk_update_messages(self, messages: list[BroadcastMessageDto]) -> None: ...

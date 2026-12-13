from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from src.application.dto import TransactionDto


@dataclass(frozen=True)
class Delivery:
    kind: str
    source_id: UUID
    user_id: int
    attempt: int
    created_at: datetime
    payload: dict[str, Any]


class Outbox(Protocol):
    async def stage(
        self, kind: str, source_id: UUID, user_id: int, payload: dict[str, Any] | None = None
    ) -> None: ...
    async def claim(self, kind: str, source_id: UUID) -> Delivery | None: ...
    async def issued(
        self, job: Delivery, order: TransactionDto, previous: dict[str, Any]
    ) -> None: ...
    async def finish(self, job: Delivery, status: str, reason: str | None = None) -> None: ...
    async def wake(self) -> None: ...

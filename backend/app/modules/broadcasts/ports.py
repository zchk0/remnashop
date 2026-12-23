from datetime import datetime
from typing import Optional, Protocol

from app.modules.broadcasts.dto import AppAnnouncementDto


class AppAnnouncements(Protocol):
    """The feed and pushes of the customer apps. Call inside the caller's transaction."""

    async def count_installations(self, now: datetime, *, guests_only: bool) -> int: ...

    async def publish(self, announcement: AppAnnouncementDto, now: datetime) -> None: ...

    async def withdraw(self, broadcast_id: int) -> bool:
        """False when it is no longer in the feed."""
        ...

    async def count_reads(self, broadcast_id: int) -> Optional[int]:
        """None when it is no longer in the feed."""
        ...

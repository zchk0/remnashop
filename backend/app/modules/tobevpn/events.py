from dataclasses import dataclass
from typing import ClassVar

from app.core.events import EventCategory, UserEvent


# no link here: the payload lands in the audit log
@dataclass(frozen=True, kw_only=True)
class DeviceLinkResetEvent(UserEvent):
    category: ClassVar[EventCategory] = EventCategory.SUBSCRIPTION
    subscription_id: int

from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Optional

from app.core.events import ActorEvent, ActorTargetEvent, EventCategory, UserEvent


@dataclass(frozen=True, kw_only=True)
class ChannelTaskCompletedEvent(UserEvent):
    category: ClassVar[EventCategory] = EventCategory.USER
    task_id: int
    task_title: str
    channel_id: int
    channel_url: str
    days: int
    reset_traffic: bool
    discount: int
    discount_before: int
    discount_after: int
    subscription_id: Optional[int] = None
    # only when the reward put another plan in place of the one before
    previous_plan_snapshot: Optional[dict[str, Any]] = None
    # ISO 8601; the first is None with days given when there was no subscription
    expire_before: Optional[str] = None
    expire_after: Optional[str] = None
    # bytes; None when nothing was reset or the panel didn't say
    traffic_before: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class ChannelTaskChangedEvent(ActorEvent):
    category: ClassVar[EventCategory] = EventCategory.SETTINGS
    action: Literal["create", "update", "delete", "reset_completions"]
    task_id: int
    title: str
    changed_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class TaskerSettingsChangedEvent(ActorEvent):
    category: ClassVar[EventCategory] = EventCategory.SETTINGS
    changed_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class ChannelTaskClaimSettledEvent(ActorTargetEvent):
    """An admin stepped into a reward that didn't finish by itself."""

    category: ClassVar[EventCategory] = EventCategory.USER
    action: Literal["retry", "close"]
    claim_id: int
    task_id: int

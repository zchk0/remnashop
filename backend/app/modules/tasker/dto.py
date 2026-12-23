from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum, auto
from typing import Any, Final, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import ButtonStyleKind
from app.modules.users import UserDto

TITLE_MAX_LENGTH: Final[int] = 128
DAYS_MAX: Final[int] = 3650
CHANNEL_URL_PREFIX: Final[str] = "https://t.me/"


class TaskerAudience(StrEnum):
    ALL = auto()
    ADMINS = auto()
    SELECTED = auto()


class TaskClaimStatus(StrEnum):
    # place and reward are reserved, part of the reward may be in already
    PENDING = auto()
    COMPLETED = auto()


class TaskClaimOutcome(StrEnum):
    DONE = auto()
    UNAVAILABLE = auto()
    FULL = auto()
    ALREADY_CLAIMED = auto()
    NOT_SUBSCRIBED = auto()
    SUBSCRIPTION_REQUIRED = auto()
    PLAN_UNAVAILABLE = auto()
    FINISH_PENDING = auto()
    # Telegram gave no answer about the membership
    CHECK_FAILED = auto()
    # reserved; the worker goes on with it
    DELAYED = auto()
    # reserved, but only an admin can finish it
    REVIEW_REQUIRED = auto()


class TaskerSettingsDto(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool = False
    audience: TaskerAudience = TaskerAudience.ADMINS
    allowed_telegram_ids: list[int] = Field(default_factory=list)
    button_text: str = "🎁 Заработай бесплатные дни"
    button_color: Optional[ButtonStyleKind] = ButtonStyleKind.SUCCESS
    subscriber_price: str = "Уточните в поддержке"

    def allows(self, user: UserDto) -> bool:
        if not self.enabled or user.is_blocked or user.telegram_id is None:
            return False
        if self.audience is TaskerAudience.ADMINS:
            return user.is_privileged
        return self.audience is TaskerAudience.ALL or user.telegram_id in self.allowed_telegram_ids


@dataclass(frozen=True, kw_only=True)
class UpdateTaskerSettingsDto:
    enabled: Optional[bool] = None
    audience: Optional[TaskerAudience] = None
    allowed_telegram_ids: Optional[list[int]] = None
    button_text: Optional[str] = None
    button_color: Optional[ButtonStyleKind] = None
    subscriber_price: Optional[str] = None
    # fields sent as null: written back as None
    cleared: frozenset[str] = frozenset()


class ChannelTaskDto(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    title: str
    channel_id: int
    channel_url: str
    days: int
    reset_traffic: bool
    discount: int
    max_claims: Optional[int] = None
    is_active: bool
    # given to a customer without a subscription
    plan_id: Optional[int] = None
    # replaces a trial; without it the days go to the trial itself
    trial_plan_id: Optional[int] = None
    trial_days: Optional[int] = None
    created_at: Optional[datetime] = None
    claims_count: int = 0
    completed_count: int = 0

    @property
    def is_full(self) -> bool:
        return self.max_claims is not None and self.claims_count >= self.max_claims

    @property
    def places_left(self) -> Optional[int]:
        return None if self.max_claims is None else max(0, self.max_claims - self.claims_count)


@dataclass(frozen=True, kw_only=True)
class CreateChannelTaskDto:
    title: str
    channel_id: int
    channel_url: str
    days: int = 0
    reset_traffic: bool = False
    discount: int = 0
    max_claims: Optional[int] = None
    is_active: bool = False
    plan_id: Optional[int] = None
    trial_plan_id: Optional[int] = None
    trial_days: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class UpdateChannelTaskDto:
    task_id: int
    title: Optional[str] = None
    channel_id: Optional[int] = None
    channel_url: Optional[str] = None
    days: Optional[int] = None
    reset_traffic: Optional[bool] = None
    discount: Optional[int] = None
    max_claims: Optional[int] = None
    is_active: Optional[bool] = None
    plan_id: Optional[int] = None
    trial_plan_id: Optional[int] = None
    trial_days: Optional[int] = None
    # fields sent as null: written back as None
    cleared: frozenset[str] = frozenset()


class TaskRewardDto(BaseModel):
    """What one customer gets, fixed when the place is reserved: a later edit of the task
    doesn't change it."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    days: int = 0
    # the days come as a new subscription to this plan
    plan_id: Optional[int] = None
    subscription_id: Optional[int] = None
    reset_traffic: bool = False
    discount: int = 0


class TaskSnapshotDto(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    title: str = ""
    channel_id: int = 0
    channel_url: str = ""


class SubscriptionBeforeDto(BaseModel):
    """For the event: what the customer had when the place was reserved."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    expire_at: Optional[datetime] = None
    plan_snapshot: Optional[dict[str, Any]] = None
    used_traffic: Optional[int] = None


class TaskClaimDto(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    task_id: int
    user_id: int
    status: TaskClaimStatus
    task: TaskSnapshotDto
    # None for a row the old service left
    reward: Optional[TaskRewardDto] = None
    before: SubscriptionBeforeDto = SubscriptionBeforeDto()
    subscription_applied: bool = False
    reset_applied: bool = False
    # the subscription the days went to
    applied_subscription_id: Optional[int] = None
    attempt_count: int = 0
    next_attempt_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    @property
    def is_completed(self) -> bool:
        return self.status is TaskClaimStatus.COMPLETED

    def is_running(self, now: datetime) -> bool:
        # an attempt clears the last error and holds the row until next_attempt_at
        return (
            self.last_error is None
            and self.next_attempt_at is not None
            and self.next_attempt_at > now
        )

    @property
    def reward_key(self) -> str:
        return f"channel_task:{self.id}"


@dataclass(frozen=True, kw_only=True)
class CreateTaskClaimDto:
    task: ChannelTaskDto
    user_id: int
    reward: TaskRewardDto
    before: SubscriptionBeforeDto


class TaskClaimItemDto(BaseModel):
    """A line of the history, the old service's rows included."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    task_id: int
    task_title: str
    user_id: int
    user_name: str
    status: TaskClaimStatus
    days: int
    reset_traffic: bool
    discount: int
    next_attempt_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None


@dataclass(frozen=True, kw_only=True)
class ListTaskClaimsDto:
    task_id: Optional[int] = None
    status: Optional[TaskClaimStatus] = None
    page: int
    page_size: int


class TaskerSummaryDto(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    completed_today: int
    completed_week: int
    completed_month: int
    completed_total: int
    pending_claims: int
    active_tasks: int
    full_tasks: int


@dataclass(frozen=True, kw_only=True)
class LookupTaskChannelDto:
    # @username, a t.me link or a numeric id
    reference: str


@dataclass(frozen=True, kw_only=True)
class TaskChannelDto:
    channel_id: int
    title: str
    # None for a private channel: its invite link is typed in
    channel_url: Optional[str]


@dataclass(frozen=True, kw_only=True)
class AvailableTaskDto:
    id: int
    title: str
    channel_url: str
    reward: TaskRewardDto


@dataclass(frozen=True, kw_only=True)
class AvailableTasksDto:
    settings: TaskerSettingsDto
    is_allowed: bool = False
    has_subscription: bool = False
    tasks: tuple[AvailableTaskDto, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ClaimTaskRewardDto:
    task_id: int

from datetime import datetime
from typing import Final, Optional

from pydantic import BaseModel, Field, field_validator

from app.core.dto import ResponseModel
from app.core.enums import ButtonStyleKind
from app.modules.tasker.dto import (
    DAYS_MAX,
    TITLE_MAX_LENGTH,
    TaskClaimOutcome,
    TaskClaimStatus,
    TaskerAudience,
)

_INT_MAX: Final[int] = 2147483647


class ChannelTaskResponse(ResponseModel):
    id: int
    title: str
    channel_id: int
    channel_url: str
    days: int
    reset_traffic: bool
    discount: int
    max_claims: Optional[int]
    is_active: bool
    is_full: bool
    plan_id: Optional[int]
    trial_plan_id: Optional[int]
    trial_days: Optional[int]
    # places taken, the unfinished ones included
    claims_count: int
    completed_count: int
    places_left: Optional[int]
    created_at: Optional[datetime]


class ChannelTaskListResponse(ResponseModel):
    items: list[ChannelTaskResponse]
    total: int


class CreateChannelTaskRequest(BaseModel):
    title: str = Field(min_length=1, max_length=TITLE_MAX_LENGTH)
    channel_id: int = Field(lt=0)
    channel_url: str = Field(min_length=1, max_length=255)
    days: int = Field(default=0, ge=0, le=DAYS_MAX)
    reset_traffic: bool = False
    discount: int = Field(default=0, ge=0, le=100)
    max_claims: Optional[int] = Field(default=None, ge=1, le=_INT_MAX)
    is_active: bool = False
    plan_id: Optional[int] = None
    trial_plan_id: Optional[int] = None
    trial_days: Optional[int] = Field(default=None, ge=1, le=DAYS_MAX)

    @field_validator("title", "channel_url", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class UpdateChannelTaskRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=TITLE_MAX_LENGTH)
    channel_id: Optional[int] = Field(default=None, lt=0)
    channel_url: Optional[str] = Field(default=None, min_length=1, max_length=255)
    days: Optional[int] = Field(default=None, ge=0, le=DAYS_MAX)
    reset_traffic: Optional[bool] = None
    discount: Optional[int] = Field(default=None, ge=0, le=100)
    max_claims: Optional[int] = Field(default=None, ge=1, le=_INT_MAX)
    is_active: Optional[bool] = None
    plan_id: Optional[int] = None
    trial_plan_id: Optional[int] = None
    trial_days: Optional[int] = Field(default=None, ge=1, le=DAYS_MAX)

    @field_validator("title", "channel_url", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class LookupTaskChannelRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=255)


class TaskChannelResponse(ResponseModel):
    channel_id: int
    title: str
    channel_url: Optional[str]


class TaskClaimResponse(ResponseModel):
    id: int
    task_id: int
    task_title: str
    user_id: int
    user_name: str
    status: TaskClaimStatus
    days: int
    reset_traffic: bool
    discount: int
    # None on a pending one: nobody but an admin finishes it
    next_attempt_at: Optional[datetime]
    last_error: Optional[str]
    created_at: datetime
    completed_at: Optional[datetime]


class TaskClaimPageResponse(ResponseModel):
    items: list[TaskClaimResponse]
    total: int


class TaskClaimOutcomeResponse(ResponseModel):
    outcome: TaskClaimOutcome


class TaskerSummaryResponse(ResponseModel):
    completed_today: int
    completed_week: int
    completed_month: int
    completed_total: int
    pending_claims: int
    active_tasks: int
    full_tasks: int


class TaskerSettingsResponse(ResponseModel):
    enabled: bool
    audience: TaskerAudience
    allowed_telegram_ids: list[int]
    button_text: str
    button_color: Optional[ButtonStyleKind]
    subscriber_price: str


class UpdateTaskerSettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    audience: Optional[TaskerAudience] = None
    allowed_telegram_ids: Optional[list[int]] = Field(default=None, max_length=1000)
    button_text: Optional[str] = Field(default=None, min_length=1, max_length=64)
    # null is Telegram's default look
    button_color: Optional[ButtonStyleKind] = None
    subscriber_price: Optional[str] = Field(default=None, min_length=1, max_length=80)

    @field_validator("button_text", "subscriber_price", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("allowed_telegram_ids")
    @classmethod
    def _positive(cls, value: Optional[list[int]]) -> Optional[list[int]]:
        if value is None:
            return None
        if any(item <= 0 for item in value):
            raise ValueError("A Telegram id is a positive number")
        return sorted(set(value))

import re
from datetime import datetime
from typing import Final, Optional

from pydantic import BaseModel, Field, HttpUrl, field_validator

from app.core.dto import ResponseModel
from app.modules.notifications.dto import NotificationGroup

_EMAIL: Final[re.Pattern[str]] = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class NotificationChannelsResponse(ResponseModel):
    channels: dict[str, list[str]]
    # only the types set apart from their group
    event_channels: dict[str, list[str]]
    # groups whose bot messages go to a shared chat instead of the admins
    chat_only_groups: list[NotificationGroup]
    # group -> its event types
    event_types: dict[str, list[str]]
    available_groups: list[str]
    available_channels: list[str]
    is_push_configured: bool
    telegram_available: bool


class UpdateNotificationChannelsRequest(BaseModel):
    channels: dict[str, list[str]]
    # event type -> channels; a type left out follows its group
    event_channels: dict[str, list[str]] = Field(default_factory=dict)


class NotificationChatResponse(ResponseModel):
    group: NotificationGroup
    chat_id: int
    chat_title: str
    topic_id: Optional[int]
    also_personal: bool
    disabled_event_types: list[str]


class NotificationChatListResponse(ResponseModel):
    items: list[NotificationChatResponse]
    total: int
    # every group with its event types, configured or not
    event_types: dict[str, list[str]]


class SaveNotificationChatRequest(BaseModel):
    # an id, @username or a t.me link, one to a topic included
    chat: str = Field(min_length=1, max_length=255)
    topic_id: Optional[int] = Field(default=None, ge=1, le=2_147_483_647)
    also_personal: bool = False
    disabled_event_types: list[str] = Field(default_factory=list, max_length=100)


class NotificationSettingsResponse(ResponseModel):
    is_push_configured: bool
    vapid_public_key: Optional[str]
    vapid_contact: Optional[str]
    daily_report_hour: int


class UpdateNotificationSettingsRequest(BaseModel):
    # an email, stored as the mailto: subject push services want (RFC 8292); can't be cleared
    vapid_contact: Optional[str] = Field(default=None, max_length=255)
    daily_report_hour: Optional[int] = Field(default=None, ge=0, le=23)

    @field_validator("vapid_contact")
    @classmethod
    def email_to_mailto(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        email = value.strip().removeprefix("mailto:")
        if not _EMAIL.match(email):
            raise ValueError("vapid_contact must be an email")
        return f"mailto:{email}"


class PushPublicKeyResponse(ResponseModel):
    public_key: Optional[str]


class PushSubscriptionKeysRequest(BaseModel):
    p256dh: str = Field(min_length=1, max_length=255)
    auth: str = Field(min_length=1, max_length=255)


class SubscribePushRequest(BaseModel):
    endpoint: HttpUrl
    keys: PushSubscriptionKeysRequest

    @field_validator("endpoint")
    @classmethod
    def https_only(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https":
            raise ValueError("endpoint must be https")
        return value


class PushSubscriptionResponse(ResponseModel):
    id: int
    endpoint: str
    user_agent: Optional[str]
    created_at: datetime
    last_seen_at: datetime


class PushSubscriptionListResponse(ResponseModel):
    items: list[PushSubscriptionResponse]
    total: int


class TestPushResponse(ResponseModel):
    delivered: int

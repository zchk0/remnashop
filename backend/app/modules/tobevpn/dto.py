from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum, auto
from typing import Any, Final, Optional
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr
from remnapy.models import GetSubscriptionInfoResponseDto
from remnapy.models.hwid import HwidDeviceDto

from app.core.dto import BaseDto
from app.core.enums import (
    Currency,
    PlanType,
    PromocodeRewardType,
    PurchaseType,
    SubscriptionStatus,
    UpperStrEnum,
)
from app.modules.plans import PlanDto
from app.modules.subscriptions import SubscriptionDto
from app.modules.transactions import MethodQuoteDto

NOTIFICATION_PREVIEW_LENGTH: Final[int] = 180
PUSH_LIFETIME: Final[timedelta] = timedelta(days=1)
NOTIFICATION_LIFETIME: Final[timedelta] = timedelta(days=30)


class DeviceBindingDto(BaseDto):
    device_id: str
    telegram_id: Optional[int]
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]
    short_uuid: Optional[str]
    platform: Optional[str]
    anon_traffic_bytes: Optional[int]

    @property
    def is_bound(self) -> bool:
        return (
            self.telegram_id is not None
            or self.panel_user_id is not None
            or bool(self.panel_user_uuid)
        )


class LinkedDeviceDto(DeviceBindingDto):
    device_name: Optional[str]
    device_type: Optional[str]


class DeviceSessionDto(DeviceBindingDto):
    session_id: UUID
    verified_telegram_id: Optional[int]


@dataclass(frozen=True, kw_only=True)
class DeviceTokensDto:
    access_token: SecretStr
    refresh_token: SecretStr


@dataclass(frozen=True, kw_only=True)
class RotateDeviceSessionDto:
    used_hash: str
    access_hash: str
    refresh_hash: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    now: datetime


@dataclass(frozen=True, kw_only=True)
class OpenDeviceSessionDto:
    device_id: str
    access_hash: str
    refresh_hash: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    platform: Optional[str]
    integrity_hash: Optional[str]
    now: datetime


@dataclass(frozen=True, kw_only=True)
class BootstrapDeviceDto:
    device_id: str
    platform: Optional[str]
    integrity_token: Optional[SecretStr]


@dataclass(frozen=True, kw_only=True)
class IssuedDeviceSessionDto:
    tokens: DeviceTokensDto
    expires_in: int
    refresh_expires_in: int
    # None: the session outlived the device's own row
    device: Optional[LinkedDeviceDto]


@dataclass(frozen=True, kw_only=True)
class RegisterDeviceDto:
    session: DeviceSessionDto
    telegram_id: int
    device_name: Optional[str]
    device_type: Optional[str]
    platform: Optional[str]


@dataclass(frozen=True, kw_only=True)
class BindDeviceDto:
    device_id: str
    panel_user_id: int
    short_uuid: str
    device_name: Optional[str]
    device_type: Optional[str]
    platform: Optional[str]


@dataclass(frozen=True, kw_only=True)
class UnlinkDeviceDto:
    session: DeviceSessionDto
    telegram_id: int
    device_id: str
    reset_subscription: bool


class DeviceTrialRefusal(UpperStrEnum):
    PANEL_USER_NOT_FOUND = auto()
    REGISTRATION_CLOSED = auto()
    REGISTRATION_INVITE_ONLY = auto()
    TRIAL_NOT_CONFIGURED = auto()
    NOT_CREATED = auto()


@dataclass(frozen=True, kw_only=True)
class DevicePanelUserDto:
    panel_user_id: int
    panel_user_uuid: Optional[str]
    short_uuid: str
    telegram_id: Optional[int]
    traffic_limit_bytes: int
    traffic_used_bytes: int
    anon_traffic_bytes: int
    max_devices: int
    is_anonymous: bool
    # only for a user created by this very request
    trial_plan_id: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class SaveDeviceEmailDto:
    session: DeviceSessionDto
    email: str
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]


@dataclass(frozen=True, kw_only=True)
class DeviceReferrerDto:
    telegram_id: int
    referrer_telegram_id: int


class ReferrerRefusal(UpperStrEnum):
    USER_NOT_FOUND = auto()
    REFERRER_NOT_FOUND = auto()
    SELF = auto()
    ALREADY_ASSIGNED = auto()
    PROGRAM_DISABLED = auto()
    CYCLE = auto()
    NOT_ASSIGNED = auto()


class AppliedPromocodeDto(BaseDto):
    promocode_id: int
    code: str
    reward_type: str
    reward: Optional[int]
    plan_snapshot: Optional[dict[str, Any]]
    activated_at: datetime


@dataclass(frozen=True, kw_only=True)
class ListAppliedPromocodesDto:
    telegram_id: int
    limit: int
    offset: int


@dataclass(frozen=True, kw_only=True)
class AppliedPromocodesDto:
    items: list[AppliedPromocodeDto]
    total: int
    discount_percent: int


@dataclass(frozen=True, kw_only=True)
class PromocodeFlagsDto:
    reset_traffic: bool
    is_yearly: bool


@dataclass(frozen=True, kw_only=True)
class ActivateDevicePromocodeDto:
    telegram_id: int
    code: str
    request_id: UUID


@dataclass(frozen=True, kw_only=True)
class CreateDeviceActivationDto:
    promocode_id: int
    user_id: int
    request_id: UUID
    code: str
    reward_type: PromocodeRewardType
    reward: Optional[int]
    plan_snapshot: Optional[dict[str, Any]]
    reset_traffic: bool
    target_subscription_id: Optional[int]


class DeviceActivationStatus(UpperStrEnum):
    APPLIED = auto()
    # reserved by the old service, which finishes it itself
    PENDING = auto()
    FAILED = auto()
    # reserved here while a retry is due, waiting for a person otherwise
    REQUIRES_REVIEW = auto()


class DeviceActivationDto(BaseDto):
    promocode_id: int
    user_id: int
    request_id: UUID
    code: str
    reward_type: PromocodeRewardType
    reward: Optional[int]
    plan_snapshot: Optional[dict[str, Any]]
    reset_traffic: bool
    status: DeviceActivationStatus
    target_subscription_id: Optional[int]
    attempt_count: int
    next_retry_at: Optional[datetime]

    @property
    def is_applied(self) -> bool:
        return self.status is DeviceActivationStatus.APPLIED

    @property
    def is_unfinished(self) -> bool:
        return self.status is DeviceActivationStatus.PENDING or (
            self.status is DeviceActivationStatus.REQUIRES_REVIEW and self.next_retry_at is not None
        )

    @property
    def reward_key(self) -> str:
        return f"device-promocode:{self.id}"


@dataclass(frozen=True, kw_only=True)
class DeviceTrialConfigDto:
    trial_plan_id: int
    trial_plan_name: str
    free_squad_uuids: list[str]
    external_squad_uuid: Optional[str]
    free_trial_traffic_bytes: int
    free_trial_days: int

    @property
    def free_squad_uuid(self) -> Optional[str]:
        return self.free_squad_uuids[0] if self.free_squad_uuids else None


class DeviceReferralUserDto(BaseDto):
    telegram_id: Optional[int]
    display_name: str


class DeviceReferralDto(DeviceReferralUserDto):
    level: int
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class ListDeviceReferralsDto:
    telegram_id: int
    limit: int
    offset: int


@dataclass(frozen=True, kw_only=True)
class DeviceReferralsDto:
    referral_code: str
    referral_url: str
    referrer: Optional[DeviceReferralUserDto]
    items: list[DeviceReferralDto]
    total: int


class DeviceSubscriptionRefDto(BaseDto):
    remnawave_user_id: int
    # the panel's old uuid, kept for the apps released before numeric ids
    user_remna_id: Optional[UUID]


@dataclass(frozen=True, kw_only=True)
class PanelDeviceDto:
    device: HwidDeviceDto
    name: Optional[str]


@dataclass(frozen=True, kw_only=True)
class PanelDevicesDto:
    limit: int
    items: list[PanelDeviceDto]


@dataclass(frozen=True, kw_only=True)
class PanelSubscriptionInfoDto:
    info: GetSubscriptionInfoResponseDto
    next_traffic_reset_at: Optional[datetime]


@dataclass(frozen=True, kw_only=True)
class DevicePriceDto:
    currency: Currency
    amount: Decimal
    discount_percent: int


@dataclass(frozen=True, kw_only=True)
class DeviceDurationDto:
    id: int
    days: int
    order_index: int
    start_param: str
    # empty when the plan can't be bought in the bot right now
    payment_url: str
    prices: list[DevicePriceDto]
    methods: list[MethodQuoteDto]


@dataclass(frozen=True, kw_only=True)
class DevicePlanDto:
    plan: PlanDto
    purchase_type: PurchaseType
    durations: list[DeviceDurationDto]


@dataclass(frozen=True, kw_only=True)
class DeviceCatalogueDto:
    discount_percent: int
    plans: list[DevicePlanDto]


@dataclass(frozen=True, kw_only=True)
class DeviceSubscriptionDto:
    subscription: SubscriptionDto
    plan_type: PlanType
    # `status` may outlive the term: a lost webhook, or a grace period past it
    current_status: SubscriptionStatus
    user_remna_id: Optional[UUID]
    next_traffic_reset_at: Optional[datetime]
    renewal_url: Optional[str]


@dataclass(frozen=True, kw_only=True)
class DeviceLinkSyncDto:
    # None when the shop has none for this link, or it is somebody else's
    subscription: Optional[DeviceSubscriptionDto]
    url_changed: bool
    devices_updated: int


@dataclass(frozen=True, kw_only=True)
class ResetDeviceLinkDto:
    panel_user_id: int
    short_uuid: str
    telegram_id: Optional[int]
    traffic_limit_bytes: int
    traffic_used_bytes: int
    max_devices: int
    subscription_url: str
    subscription: Optional[DeviceSubscriptionDto]
    url_changed: bool
    devices_updated: int


@dataclass(frozen=True, kw_only=True)
class DeviceLinkResetDto:
    """What a new subscription link changed on the shop's side."""

    url: str
    subscription: Optional[DeviceSubscriptionDto]
    url_changed: bool
    devices_updated: int
    # queued: the worker sends it
    customer_notified: bool


@dataclass(frozen=True, kw_only=True)
class UnlinkedDeviceDto:
    remaining_devices: Optional[int]
    link_reset: Optional[DeviceLinkResetDto]
    subscription_url: Optional[str]
    subscription: Optional[DeviceSubscriptionDto]


class DeviceSignInStatus(StrEnum):
    """Stored in lower case; the apps read the same words."""

    PENDING = auto()
    COMPLETED = auto()


class TvPairingStatus(StrEnum):
    """`expired` is only ever answered, never stored."""

    PENDING = auto()
    COMPLETED = auto()
    EXPIRED = auto()


class DeviceSignInOutcome(UpperStrEnum):
    UNKNOWN_TOKEN = auto()
    DONE = auto()
    ALREADY_USED = auto()
    DEVICE_LIMIT = auto()
    TRIAL_USED = auto()
    NO_TRIAL_PLAN = auto()
    TRIAL_FAILED = auto()
    CAPTCHA_REQUIRED = auto()
    FAILED = auto()


class DeviceSignInRequestDto(BaseDto):
    device_id: str
    device_session_id: Optional[UUID]
    status: DeviceSignInStatus
    telegram_id: Optional[int]
    short_uuid: Optional[str]
    created_at: datetime


class TvPairingDto(BaseDto):
    device_id: str
    # codes of the first app versions have none
    device_session_id: Optional[UUID]
    status: TvPairingStatus
    telegram_id: Optional[int]
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class RequestDeviceSignInDto:
    session: DeviceSessionDto
    token: Optional[str]
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]


@dataclass(frozen=True, kw_only=True)
class ConfirmDeviceSignInDto:
    token: str


@dataclass(frozen=True, kw_only=True)
class DeviceSignInDto:
    outcome: DeviceSignInOutcome
    device_limit: int = 0


@dataclass(frozen=True, kw_only=True)
class ConfirmTvPairingDto:
    session: DeviceSessionDto
    telegram_id: int
    code: str


@dataclass(frozen=True, kw_only=True)
class TvPairingStateDto:
    status: TvPairingStatus
    telegram_id: Optional[int] = None
    short_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class DeviceAccountDto:
    name: str
    username: Optional[str]
    is_admin: bool
    current: Optional[DeviceSubscriptionDto]


@dataclass(frozen=True, kw_only=True)
class NotificationReaderDto:
    """`key` owns the read marks: an account shares them between its devices."""

    key: str
    user_id: Optional[int]
    is_guest: bool


@dataclass(frozen=True, kw_only=True)
class DeviceNotificationItemDto:
    id: UUID
    title: str
    preview: str
    published_at: datetime
    read_at: Optional[datetime]


@dataclass(frozen=True, kw_only=True)
class DeviceNotificationDto:
    id: UUID
    title: str
    body: str
    action: Optional[str]
    published_at: datetime
    read_at: Optional[datetime]


@dataclass(frozen=True, kw_only=True)
class DeviceNotificationRefDto:
    session: DeviceSessionDto
    notification_id: UUID


@dataclass(frozen=True, kw_only=True)
class RegisterPushTokenDto:
    session: DeviceSessionDto
    token: SecretStr


class NotificationAudience(UpperStrEnum):
    ALL = auto()
    PLAN = auto()
    SUBSCRIBED = auto()
    UNSUBSCRIBED = auto()
    EXPIRED = auto()
    TRIAL = auto()
    AVAILABLE_TASKS = auto()


class ScheduledNotificationDto(BaseModel):
    id: UUID
    audience: NotificationAudience
    plan_id: Optional[int]
    is_public: bool
    guests_only: bool
    telegram_linked_only: bool
    queue_push: bool


class DevicePushDto(BaseModel):
    id: int
    attempts: int
    device_id: str
    session_id: UUID
    notification_id: UUID
    title: str
    body: str
    action: Optional[str]
    published_at: datetime
    token: SecretStr

    @property
    def expires_at(self) -> datetime:
        return self.published_at + PUSH_LIFETIME


@dataclass(frozen=True, kw_only=True)
class PushResultDto:
    is_delivered: bool = False
    is_unregistered: bool = False
    # seconds; None when another attempt can't help
    retry_after: Optional[float] = None


class FcmServiceAccountDto(BaseModel):
    """The part of Google's key file the sender needs."""

    project_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    client_email: str = Field(min_length=1)
    private_key: SecretStr
    private_key_id: Optional[str] = None


@dataclass(frozen=True, kw_only=True)
class YearlyStatsDto:
    invited_count: int
    referral_rank: Optional[int]
    invited_with_purchase_count: int
    referral_bonus_days: int
    referral_bonus_points: int
    applied_promocode_count: int
    completed_task_count: int
    purchase_count: int
    renewal_count: int
    spent_by_currency: dict[Currency, Decimal]


class YearlyPromocodeDto(BaseDto):
    code: str
    is_active: bool
    deleted_at: Optional[datetime]
    reward_type: str
    reward: Optional[int]
    reset_traffic: bool
    expires_at: Optional[datetime]
    yearly_reward_key: Optional[str]


@dataclass(frozen=True, kw_only=True)
class YearlyRewardDto:
    code: str
    title: str
    description: str
    expires_at: datetime
    claimed: bool


@dataclass(frozen=True, kw_only=True)
class GetDeviceYearlyStatsDto:
    telegram_id: int
    # as requested: only an explicit campaign year brings the reward
    year: Optional[int]


@dataclass(frozen=True, kw_only=True)
class DeviceYearlyStatsDto:
    period_start: datetime
    period_end: datetime
    registered_at: Optional[datetime]
    days_since_registration: Optional[int]
    stats: YearlyStatsDto
    traffic_lifetime_bytes: Optional[int]
    traffic_percentile: Optional[int]
    reward: Optional[YearlyRewardDto]

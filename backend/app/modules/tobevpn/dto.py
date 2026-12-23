from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from remnapy.models import GetSubscriptionInfoResponseDto
from remnapy.models.hwid import HwidDeviceDto

from app.core.dto import BaseDto
from app.core.enums import Currency, PlanType, PurchaseType, SubscriptionStatus
from app.modules.plans import PlanDto
from app.modules.subscriptions import SubscriptionDto
from app.modules.transactions import MethodQuoteDto


class DeviceSessionDto(BaseDto):
    session_id: UUID
    device_id: str
    telegram_id: Optional[int]
    verified_telegram_id: Optional[int]
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]
    short_uuid: Optional[str]
    platform: Optional[str]
    anon_traffic_bytes: Optional[int]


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
class DeviceAccountDto:
    name: str
    username: Optional[str]
    is_admin: bool
    current: Optional[DeviceSubscriptionDto]

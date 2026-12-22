from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from app.core.dto import BaseDto


class DeviceSessionDto(BaseDto):
    session_id: UUID
    device_id: str
    telegram_id: Optional[int]
    verified_telegram_id: Optional[int]
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]
    short_uuid: Optional[str]
    platform: Optional[str]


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

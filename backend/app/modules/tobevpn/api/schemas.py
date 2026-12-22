from datetime import datetime
from typing import Literal, Optional

from pydantic import Field, field_serializer

from app.core.dto import ResponseModel


class DevicePromocodePlanResponse(ResponseModel):
    name: Optional[str] = None
    duration: Optional[int] = None


class DevicePromocodeResponse(ResponseModel):
    activation_id: int = Field(validation_alias="id")
    promocode_id: int
    code: str
    reward_type: str
    reward: Optional[int]
    plan_snapshot: Optional[DevicePromocodePlanResponse]
    activated_at: datetime

    # the apps get "+00:00", pydantic would write "Z"
    @field_serializer("activated_at")
    def _isoformat(self, value: datetime) -> str:
        return value.isoformat()


class DevicePromocodePageResponse(ResponseModel):
    telegram_id: int
    total: int
    limit: int
    offset: int
    promocodes: list[DevicePromocodeResponse]


class DevicePromocodesResponse(ResponseModel):
    success: Literal[True] = True
    data: DevicePromocodePageResponse


class DeviceTrialConfigResponse(ResponseModel):
    trial_plan_id: int
    trial_plan_name: str
    free_squad_uuid: Optional[str]
    free_squad_uuids: list[str]
    external_squad_uuid: Optional[str]
    free_trial_traffic_bytes: int
    free_trial_days: int


class DeviceConfigResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceTrialConfigResponse


class DeviceConfigMissingResponse(ResponseModel):
    success: Literal[False] = False
    message: str = "Trial plan is not configured"
    data: None = None


class DeviceReferralUserResponse(ResponseModel):
    telegram_id: Optional[int]
    display_name: str


class DeviceReferralResponse(DeviceReferralUserResponse):
    level: int
    created_at: datetime


class DeviceReferralPageResponse(ResponseModel):
    referral_code: str
    referral_url: str
    referrer: Optional[DeviceReferralUserResponse]
    total: int
    # the released apps read this spelling
    referals: list[DeviceReferralResponse]
    limit: int
    offset: int


class DeviceReferralsResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceReferralPageResponse

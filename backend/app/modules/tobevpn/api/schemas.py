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

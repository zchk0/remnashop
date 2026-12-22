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

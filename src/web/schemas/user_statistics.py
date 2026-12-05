from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from src.core.enums import Currency


class ToBeVpnYearlyReward(BaseModel):
    type: Literal["promocode"] = "promocode"
    code: str
    title: str
    description: str
    expires_at: datetime
    claimed: bool


class ToBeVpnUserYearlyStatsData(BaseModel):
    period_start: datetime
    period_end: datetime
    registered_at: datetime | None
    days_since_registration: int | None
    invited_count: int
    referral_rank: int | None = Field(description="Rank by direct invitations during the year.")
    invited_with_purchase_count: int = Field(
        description="Direct invitees with at least one paid transaction during the year."
    )
    referral_bonus_days: int
    referral_bonus_points: int
    applied_promocode_count: int
    completed_task_count: int
    purchase_count: int = Field(description="Paid new subscriptions and plan changes.")
    renewal_count: int
    spent_by_currency: dict[Currency, Decimal]
    traffic_lifetime_bytes: int | None = Field(
        description="Lifetime traffic from Remnawave, in bytes. Null when unavailable."
    )
    traffic_percentile: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description=(
            "Share of Telegram-linked users with higher lifetime traffic, rounded up "
            "(minimum 1%). Null when unavailable."
        ),
    )
    reward: ToBeVpnYearlyReward | None = None


class ToBeVpnUserYearlyStatsResponse(BaseModel):
    success: bool = True
    data: ToBeVpnUserYearlyStatsData

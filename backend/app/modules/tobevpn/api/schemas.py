from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import Field, field_serializer
from remnapy.enums import TrafficLimitStrategy

from app.core.constants import GB_TO_BYTES
from app.core.dto import ResponseModel
from app.core.enums import (
    Currency,
    PlanAvailability,
    PlanType,
    PurchaseType,
    SubscriptionStatus,
)
from app.modules.tobevpn.dto import DeviceAccountDto, DevicePlanDto, DeviceSubscriptionDto
from app.modules.transactions import DeviceMethodResponse, device_methods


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


class DevicePriceResponse(ResponseModel):
    currency: Currency
    amount: Decimal
    discount_percent: int


class DeviceDurationResponse(ResponseModel):
    id: int
    days: int
    order_index: int
    bot_start_param: str
    bot_payment_url: str
    prices: list[DevicePriceResponse]
    payment_methods: list[DeviceMethodResponse]


class DevicePlanResponse(ResponseModel):
    id: int
    public_code: str
    name: str
    description: Optional[str]
    type: PlanType
    availability: PlanAvailability
    purchase_type: PurchaseType
    traffic_limit: int
    traffic_limit_strategy: TrafficLimitStrategy
    device_limit: int
    tag: Optional[str]
    order_index: int
    internal_squad_uuids: list[UUID]
    external_squad_uuid: Optional[UUID]
    durations: list[DeviceDurationResponse]

    @classmethod
    def from_dto(cls, item: DevicePlanDto) -> "DevicePlanResponse":
        plan = item.plan
        return cls(
            id=plan.id,
            public_code=plan.public_code,
            name=plan.name,
            description=plan.description,
            type=plan.type,
            availability=plan.availability,
            purchase_type=item.purchase_type,
            traffic_limit=plan.traffic_limit,
            traffic_limit_strategy=plan.traffic_limit_strategy,
            device_limit=plan.device_limit,
            tag=plan.tag,
            order_index=plan.order_index,
            internal_squad_uuids=plan.internal_squads,
            external_squad_uuid=plan.external_squad,
            durations=[
                DeviceDurationResponse(
                    id=duration.id,
                    days=duration.days,
                    order_index=duration.order_index,
                    bot_start_param=duration.start_param,
                    bot_payment_url=duration.payment_url,
                    prices=[
                        DevicePriceResponse.model_validate(price, from_attributes=True)
                        for price in duration.prices
                    ],
                    payment_methods=device_methods(duration.methods),
                )
                for duration in item.durations
            ],
        )


class DeviceCatalogueResponse(ResponseModel):
    telegram_id: int
    effective_discount_percent: int
    plans: list[DevicePlanResponse]


class DevicePlansResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceCatalogueResponse


class DeviceCurrentPlanResponse(ResponseModel):
    id: int
    name: str
    type: PlanType
    tag: Optional[str]
    is_trial: bool
    duration_days: int
    traffic_limit: int
    traffic_limit_bytes: int
    traffic_limit_strategy: TrafficLimitStrategy
    device_limit: int
    internal_squad_uuids: list[UUID]
    external_squad_uuid: Optional[UUID]


class DeviceSubscriptionResponse(ResponseModel):
    id: int
    user_remna_id: Optional[UUID]
    panel_user_id: int
    status: SubscriptionStatus
    stored_status: SubscriptionStatus
    is_active: bool
    is_expired: bool
    is_unlimited: bool
    is_trial: bool
    traffic_limit: int
    traffic_limit_bytes: int
    traffic_limit_strategy: TrafficLimitStrategy
    next_traffic_reset_at: Optional[str]
    next_traffic_reset_at_ts: Optional[int]
    device_limit: int
    expire_at: Optional[str]
    expire_at_ts: Optional[int]
    created_at: Optional[str]
    created_at_ts: Optional[int]
    updated_at: Optional[str]
    updated_at_ts: Optional[int]
    url: str


class DeviceAccountResponse(ResponseModel):
    telegram_id: int
    name: str
    username: Optional[str]
    is_admin: bool
    renewal_url: Optional[str]
    current_plan: Optional[DeviceCurrentPlanResponse]
    subscription: Optional[DeviceSubscriptionResponse]

    @classmethod
    def from_dto(cls, telegram_id: int, account: DeviceAccountDto) -> "DeviceAccountResponse":
        current = account.current
        return cls(
            telegram_id=telegram_id,
            name=account.name,
            username=account.username,
            is_admin=account.is_admin,
            renewal_url=current.renewal_url if current is not None else None,
            current_plan=_current_plan(current) if current is not None else None,
            subscription=_subscription(current) if current is not None else None,
        )


class DeviceCurrentAccountResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceAccountResponse


def _isoformat(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _timestamp(value: Optional[datetime]) -> Optional[int]:
    return int(value.timestamp()) if value is not None else None


def _current_plan(current: DeviceSubscriptionDto) -> DeviceCurrentPlanResponse:
    plan = current.subscription.plan_snapshot
    return DeviceCurrentPlanResponse(
        id=plan.plan_id,
        name=plan.name,
        type=current.plan_type,
        tag=plan.tag,
        is_trial=plan.is_trial,
        duration_days=plan.duration_days,
        traffic_limit=plan.traffic_limit,
        traffic_limit_bytes=plan.traffic_limit * GB_TO_BYTES,
        traffic_limit_strategy=plan.traffic_limit_strategy,
        device_limit=plan.device_limit,
        internal_squad_uuids=plan.internal_squads,
        external_squad_uuid=plan.external_squad,
    )


def _subscription(current: DeviceSubscriptionDto) -> DeviceSubscriptionResponse:
    subscription, reset_at = current.subscription, current.next_traffic_reset_at
    return DeviceSubscriptionResponse(
        id=subscription.id,
        user_remna_id=current.user_remna_id,
        panel_user_id=subscription.remnawave_user_id,
        status=current.current_status,
        stored_status=subscription.status,
        is_active=current.current_status is SubscriptionStatus.ACTIVE,
        is_expired=current.current_status is SubscriptionStatus.EXPIRED,
        is_unlimited=subscription.is_unlimited,
        is_trial=subscription.is_trial,
        traffic_limit=subscription.traffic_limit,
        traffic_limit_bytes=subscription.traffic_limit * GB_TO_BYTES,
        traffic_limit_strategy=subscription.traffic_limit_strategy,
        next_traffic_reset_at=_isoformat(reset_at),
        next_traffic_reset_at_ts=_timestamp(reset_at),
        device_limit=subscription.device_limit,
        expire_at=_isoformat(subscription.expire_at),
        expire_at_ts=_timestamp(subscription.expire_at),
        created_at=_isoformat(subscription.created_at),
        created_at_ts=_timestamp(subscription.created_at),
        updated_at=_isoformat(subscription.updated_at),
        updated_at_ts=_timestamp(subscription.updated_at),
        url=subscription.url,
    )

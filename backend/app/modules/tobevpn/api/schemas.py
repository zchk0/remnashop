from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Final, Literal, Optional, Union
from uuid import UUID

from pydantic import (
    UUID4,
    BaseModel,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    field_serializer,
    field_validator,
)
from remnapy.enums import TrafficLimitStrategy, UserStatus

from app.core.constants import GB_TO_BYTES, INT64_MAX, T_ME
from app.core.dto import ResponseModel
from app.core.enums import (
    Currency,
    PlanAvailability,
    PlanType,
    PromocodeRewardType,
    PurchaseType,
    SubscriptionStatus,
)
from app.modules.tobevpn.dto import (
    NOTIFICATION_PREVIEW_LENGTH,
    DeviceAccountDto,
    DeviceNotificationDto,
    DevicePanelUserDto,
    DevicePlanDto,
    DeviceSignInStatus,
    DeviceSubscriptionDto,
    DeviceYearlyStatsDto,
    IssuedDeviceSessionDto,
    PanelDevicesDto,
    PanelSubscriptionInfoDto,
    ResetDeviceLinkDto,
    TvPairingStateDto,
    TvPairingStatus,
    UnlinkedDeviceDto,
)
from app.modules.transactions import DeviceMethodResponse, device_methods

# a stored preset -> what the apps open and the button's label
_NOTIFICATION_LINKS: Final[dict[str, tuple[str, str]]] = {
    "channel": (f"{T_ME}meow_meow_vpn", "Перейти в канал"),
}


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
    effective_discount_percent: int
    total: int
    limit: int
    offset: int
    promocodes: list[DevicePromocodeResponse]


class DevicePromocodesResponse(ResponseModel):
    success: Literal[True] = True
    data: DevicePromocodePageResponse


class ActivatePromocodeRequest(BaseModel):
    code: str
    request_id: UUID4


class DeviceActivationResponse(ResponseModel):
    request_id: UUID
    code: str
    reward_type: PromocodeRewardType
    reward: Optional[int]
    reset_traffic: bool
    plan_snapshot: Optional[DevicePromocodePlanResponse]


class DeviceActivationResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceActivationResponse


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
        # add-ons included: what the panel enforces
        traffic_limit=subscription.effective_traffic_limit,
        traffic_limit_bytes=subscription.effective_traffic_limit * GB_TO_BYTES,
        traffic_limit_strategy=subscription.traffic_limit_strategy,
        next_traffic_reset_at=_isoformat(reset_at),
        next_traffic_reset_at_ts=_timestamp(reset_at),
        device_limit=subscription.effective_device_limit,
        expire_at=_isoformat(subscription.expire_at),
        expire_at_ts=_timestamp(subscription.expire_at),
        created_at=_isoformat(subscription.created_at),
        created_at_ts=_timestamp(subscription.created_at),
        updated_at=_isoformat(subscription.updated_at),
        updated_at_ts=_timestamp(subscription.updated_at),
        url=subscription.url,
    )


class DeviceTrafficBytesResponse(ResponseModel):
    anon_traffic_bytes: int


class DeviceTrafficResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceTrafficBytesResponse


class LinkedDeviceResponse(ResponseModel):
    device_id: str
    hwid: str
    device_name: Optional[str]
    name: Optional[str]
    device_type: Literal["hwid"] = "hwid"
    platform: Optional[str]
    device_model: Optional[str]
    user_agent: Optional[str]
    linked_at: None = None
    last_seen_at: None = None
    created_at: datetime
    last_fetched_at: datetime


class LinkedDevicesResponse(ResponseModel):
    current_count: int
    max_devices: int
    devices: list[LinkedDeviceResponse]

    @classmethod
    def from_dto(cls, devices: PanelDevicesDto) -> "LinkedDevicesResponse":
        return cls(
            current_count=len(devices.items),
            max_devices=devices.limit,
            devices=[
                LinkedDeviceResponse(
                    device_id=item.device.hwid,
                    hwid=item.device.hwid,
                    device_name=item.name or item.device.device_model,
                    name=item.name,
                    platform=item.device.platform,
                    device_model=item.device.device_model,
                    user_agent=item.device.user_agent,
                    created_at=item.device.created_at,
                    last_fetched_at=item.device.updated_at,
                )
                for item in devices.items
            ],
        )


class LinkedDevicesResultResponse(ResponseModel):
    success: Literal[True] = True
    data: LinkedDevicesResponse


# The panel's own objects carry credentials: only what is listed here reaches the apps.
class PanelSquadResponse(ResponseModel):
    uuid: UUID
    name: str


class PanelUserTrafficResponse(ResponseModel):
    used_traffic_bytes: int
    lifetime_used_traffic_bytes: int
    online_at: Optional[datetime]
    first_connected_at: Optional[datetime]
    last_connected_node_uuid: Optional[UUID]


class PanelUserResponse(ResponseModel):
    id: int
    short_uuid: str
    username: str
    status: UserStatus
    expire_at: datetime
    subscription_url: str
    traffic_limit_bytes: int
    traffic_limit_strategy: TrafficLimitStrategy
    user_traffic: PanelUserTrafficResponse
    created_at: datetime
    updated_at: datetime
    telegram_id: Optional[int]
    email: Optional[str]
    description: Optional[str]
    tag: Optional[str]
    hwid_device_limit: Optional[int]
    external_squad_uuid: Optional[UUID]
    active_internal_squads: list[PanelSquadResponse]
    last_traffic_reset_at: Optional[datetime]


class PanelUsersResponse(ResponseModel):
    response: list[PanelUserResponse]


class PanelInboundResponse(ResponseModel):
    uuid: UUID
    profile_uuid: UUID
    tag: str
    type: str
    network: Optional[str]
    security: Optional[str]
    port: Optional[float]
    raw_inbound: None

    # the server's config with its private keys, no app reads it
    @field_validator("raw_inbound", mode="before")
    def _withhold(cls, value: object) -> None:
        return None


class PanelNodeProfileResponse(ResponseModel):
    active_config_profile_uuid: Optional[UUID]
    active_inbounds: list[PanelInboundResponse]


class PanelNodeProviderResponse(ResponseModel):
    uuid: UUID
    name: str
    favicon_link: Optional[str]
    login_url: Optional[str]
    created_at: datetime
    updated_at: datetime


class PanelNodeResponse(ResponseModel):
    uuid: UUID
    name: str
    address: str
    port: Optional[int]
    is_connected: bool
    is_disabled: bool
    is_connecting: bool
    last_status_change: Optional[datetime]
    last_status_message: Optional[str]
    xray_uptime: float
    is_traffic_tracking_active: bool
    traffic_reset_day: Optional[int]
    traffic_limit_bytes: Optional[float]
    traffic_used_bytes: Optional[float]
    notify_percent: Optional[int]
    users_online: Optional[int]
    view_position: int
    country_code: str
    consumption_multiplier: float
    created_at: datetime
    updated_at: datetime
    config_profile: PanelNodeProfileResponse
    provider_uuid: Optional[UUID]
    provider: Optional[PanelNodeProviderResponse]
    tags: list[str]
    active_plugin_uuid: Optional[UUID]
    # gone from the panel since 3.0, the released apps were built with them
    xray_version: None = None
    node_version: None = None
    cpu_count: None = None
    cpu_model: None = None
    total_ram: None = None


class PanelNodesResponse(ResponseModel):
    response: list[PanelNodeResponse]


class PanelSubscriptionUserResponse(ResponseModel):
    short_uuid: str
    username: str
    days_left: float
    traffic_used: str
    traffic_limit: str
    lifetime_traffic_used: str
    traffic_used_bytes: str
    traffic_limit_bytes: str
    lifetime_traffic_used_bytes: str
    traffic_limit_strategy: TrafficLimitStrategy
    expires_at: datetime
    user_status: UserStatus
    is_active: bool
    next_traffic_reset_at: Optional[str] = None
    next_traffic_reset_at_ts: Optional[int] = None


class PanelSubscriptionResponse(ResponseModel):
    is_found: bool
    user: PanelSubscriptionUserResponse
    links: list[str]
    ss_conf_links: dict[str, str]
    subscription_url: str

    @classmethod
    def from_dto(cls, found: PanelSubscriptionInfoDto) -> "PanelSubscriptionResponse":
        response = cls.model_validate(found.info, from_attributes=True)
        response.user.next_traffic_reset_at = _isoformat(found.next_traffic_reset_at)
        response.user.next_traffic_reset_at_ts = _timestamp(found.next_traffic_reset_at)
        return response


class PanelSubscriptionMissingResponse(ResponseModel):
    is_found: Literal[False] = False
    user: None = None
    links: None = None
    subscription_url: None = None


class PanelSubscriptionInfoResponse(ResponseModel):
    response: Union[PanelSubscriptionResponse, PanelSubscriptionMissingResponse]


class DeviceNotificationItemResponse(ResponseModel):
    id: UUID
    title: str
    preview: str
    published_at: datetime
    read_at: Optional[datetime]


class DeviceNotificationsResponse(ResponseModel):
    success: Literal[True] = True
    data: list[DeviceNotificationItemResponse]


class DeviceNotificationResponse(DeviceNotificationItemResponse):
    body: str
    action: Optional[str]


class DeviceNotificationLinkResponse(DeviceNotificationResponse):
    action_url: str
    action_label: str


class DeviceNotificationResultResponse(ResponseModel):
    success: Literal[True] = True
    data: Union[DeviceNotificationLinkResponse, DeviceNotificationResponse]

    @classmethod
    def from_dto(cls, notification: DeviceNotificationDto) -> "DeviceNotificationResultResponse":
        plain = DeviceNotificationResponse(
            id=notification.id,
            title=notification.title,
            preview=notification.body[:NOTIFICATION_PREVIEW_LENGTH],
            published_at=notification.published_at,
            read_at=notification.read_at,
            body=notification.body,
            action=notification.action,
        )
        link = _NOTIFICATION_LINKS.get(notification.action or "")
        if link is None:
            return cls(data=plain)
        url, label = link
        fields = {**plain.model_dump(), "action": "url", "action_url": url, "action_label": label}
        return cls(data=DeviceNotificationLinkResponse(**fields))


class DeviceNotificationReadResponse(ResponseModel):
    read_at: datetime


class DeviceNotificationReadResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceNotificationReadResponse


class RegisterPushTokenRequest(BaseModel):
    token: SecretStr = Field(min_length=1, max_length=512)


class DeviceYearlyRewardResponse(ResponseModel):
    type: Literal["promocode"] = "promocode"
    code: str
    title: str
    description: str
    expires_at: datetime
    claimed: bool


class DeviceYearlyStatsResponse(ResponseModel):
    period_start: datetime
    period_end: datetime
    registered_at: Optional[datetime]
    days_since_registration: Optional[int]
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
    traffic_lifetime_bytes: Optional[int]
    traffic_percentile: Optional[int]
    reward: Optional[DeviceYearlyRewardResponse]

    @classmethod
    def from_dto(cls, yearly: DeviceYearlyStatsDto) -> "DeviceYearlyStatsResponse":
        return cls(
            **asdict(yearly.stats),
            period_start=yearly.period_start,
            period_end=yearly.period_end,
            registered_at=yearly.registered_at,
            days_since_registration=yearly.days_since_registration,
            traffic_lifetime_bytes=yearly.traffic_lifetime_bytes,
            traffic_percentile=yearly.traffic_percentile,
            reward=(
                DeviceYearlyRewardResponse.model_validate(yearly.reward, from_attributes=True)
                if yearly.reward is not None
                else None
            ),
        )


class DeviceYearlyStatsResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceYearlyStatsResponse


# Postgres refuses NUL in a text
NO_NUL: Final[str] = r"^[^\x00]*$"


class BootstrapDeviceRequest(BaseModel):
    device_id: Annotated[str, StringConstraints(max_length=128, pattern=NO_NUL)]
    platform: Annotated[Optional[str], Field(max_length=64, pattern=NO_NUL)] = None
    integrity_token: Optional[SecretStr] = None


class RefreshDeviceRequest(BaseModel):
    refresh_token: SecretStr


class DeviceSessionResponse(ResponseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int
    refresh_expires_in: int
    device_id: Optional[str]
    telegram_id: Optional[int]
    panel_user_uuid: Optional[str]
    panel_user_id: Optional[int]
    short_uuid: Optional[str]
    is_linked: bool

    @classmethod
    def from_dto(cls, issued: IssuedDeviceSessionDto) -> "DeviceSessionResponse":
        device = issued.device
        return cls(
            access_token=issued.tokens.access_token.get_secret_value(),
            refresh_token=issued.tokens.refresh_token.get_secret_value(),
            expires_in=issued.expires_in,
            refresh_expires_in=issued.refresh_expires_in,
            device_id=device.device_id if device is not None else None,
            telegram_id=device.telegram_id if device is not None else None,
            panel_user_uuid=device.panel_user_uuid if device is not None else None,
            panel_user_id=device.panel_user_id if device is not None else None,
            short_uuid=device.short_uuid if device is not None else None,
            is_linked=device is not None and device.is_bound,
        )


class DeviceSessionResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceSessionResponse


class DeviceDoneResponse(ResponseModel):
    success: Literal[True] = True
    data: None = None


class DeviceRefusalResponse(ResponseModel):
    """The apps read `success` before the status, so these refusals go out as 200."""

    success: Literal[False] = False
    message: str


class DeviceRegistrationClosedResponse(DeviceRefusalResponse):
    code: str


class RegisterDeviceRequest(BaseModel):
    device_id: Optional[str] = None
    telegram_id: Optional[int] = None
    device_name: Annotated[Optional[str], Field(max_length=256, pattern=NO_NUL)] = None
    device_type: Annotated[Optional[str], Field(max_length=32, pattern=NO_NUL)] = None
    platform: Annotated[Optional[str], Field(max_length=64, pattern=NO_NUL)] = None


class UnlinkDeviceRequest(BaseModel):
    # any client's HWID, longer than the apps' own ids at times
    device_id: Annotated[Optional[str], Field(pattern=NO_NUL)] = None
    telegram_id: Optional[int] = None
    reset_subscription: bool = True


class DeviceUnlinkedResponse(ResponseModel):
    remaining_devices: Optional[int]
    subscription_url: Optional[str]
    subscription_link_reset: bool
    bot_subscription_updated: bool
    bot_subscription_changed: bool
    linked_devices_updated: int
    notification_sent: bool

    @classmethod
    def from_dto(cls, unlinked: UnlinkedDeviceDto) -> "DeviceUnlinkedResponse":
        reset = unlinked.link_reset
        answer = DeviceUnlinkedResponse(
            remaining_devices=unlinked.remaining_devices,
            subscription_url=unlinked.subscription_url,
            subscription_link_reset=reset is not None,
            bot_subscription_updated=reset is not None and reset.subscription is not None,
            bot_subscription_changed=reset is not None and reset.url_changed,
            linked_devices_updated=reset.devices_updated if reset is not None else 0,
            notification_sent=reset is not None and reset.customer_notified,
        )
        if unlinked.subscription is None:
            return answer
        return DeviceUnlinkedAccountResponse(
            **answer.model_dump(),
            current_plan=_current_plan(unlinked.subscription),
            subscription=_subscription(unlinked.subscription),
        )


class DeviceUnlinkedAccountResponse(DeviceUnlinkedResponse):
    current_plan: DeviceCurrentPlanResponse
    subscription: DeviceSubscriptionResponse


class DeviceUnlinkedResultResponse(ResponseModel):
    success: Literal[True] = True
    data: Union[DeviceUnlinkedAccountResponse, DeviceUnlinkedResponse]


class EnsureDeviceUserRequest(BaseModel):
    device_id: Optional[str] = None


class DevicePanelUserResponse(ResponseModel):
    short_uuid: str
    panel_user_uuid: Optional[str]
    panel_user_id: int
    traffic_limit_bytes: int
    traffic_used_bytes: int
    anon_traffic_bytes: int
    max_devices: int
    is_anonymous: bool
    telegram_id: Optional[int]

    @classmethod
    def from_dto(cls, user: DevicePanelUserDto) -> "DevicePanelUserResponse":
        model = DevicePanelUserResponse if user.trial_plan_id is None else DeviceTrialUserResponse
        return model.model_validate(user, from_attributes=True)


class DeviceTrialUserResponse(DevicePanelUserResponse):
    trial_plan_id: int


class DevicePanelUserResultResponse(ResponseModel):
    success: Literal[True] = True
    data: Union[DeviceTrialUserResponse, DevicePanelUserResponse]


class SaveDeviceEmailRequest(BaseModel):
    panel_user_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None
    email: EmailStr


class AssignReferrerRequest(BaseModel):
    referrer_id: int = Field(gt=0, le=INT64_MAX, description="Telegram ID of the referrer")


class DeviceReferrerResponse(ResponseModel):
    referrer_id: int
    created: bool


class DeviceReferrerResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceReferrerResponse


class RequestDeviceSignInRequest(BaseModel):
    device_id: Optional[str] = None
    auth_token: Annotated[Optional[str], Field(max_length=256, pattern=NO_NUL)] = None
    panel_user_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None


class DeviceSignInTokenResponse(ResponseModel):
    auth_token: str


class DeviceSignInTokenResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceSignInTokenResponse


class DeviceSignInStatusResponse(ResponseModel):
    status: DeviceSignInStatus
    telegram_id: Optional[int]
    short_uuid: Optional[str]


class DeviceSignInStatusResultResponse(ResponseModel):
    success: Literal[True] = True
    data: DeviceSignInStatusResponse


class CreateTvPairingRequest(BaseModel):
    device_id: Optional[str] = None


class TvPairingCodeResponse(ResponseModel):
    code: str
    expires_in: int


class TvPairingCodeResultResponse(ResponseModel):
    success: Literal[True] = True
    data: TvPairingCodeResponse


class ConfirmTvPairingRequest(BaseModel):
    code: Annotated[str, Field(pattern=NO_NUL)]
    telegram_id: Optional[int] = None


class TvPairingWaitingResponse(ResponseModel):
    status: Literal[TvPairingStatus.PENDING, TvPairingStatus.EXPIRED]
    telegram_id: None = None


class TvPairingCompletedResponse(ResponseModel):
    status: Literal[TvPairingStatus.COMPLETED] = TvPairingStatus.COMPLETED
    telegram_id: Optional[int]
    short_uuid: Optional[str]
    # the panel has none any more; the apps still read the field
    panel_user_uuid: None = None
    panel_user_id: Optional[int]


class TvPairingStateResultResponse(ResponseModel):
    success: Literal[True] = True
    data: Union[TvPairingWaitingResponse, TvPairingCompletedResponse]

    @classmethod
    def from_dto(cls, state: TvPairingStateDto) -> "TvPairingStateResultResponse":
        if state.status is TvPairingStatus.COMPLETED:
            return cls(
                data=TvPairingCompletedResponse(
                    telegram_id=state.telegram_id,
                    short_uuid=state.short_uuid,
                    panel_user_id=state.panel_user_id,
                )
            )
        return cls(data=TvPairingWaitingResponse(status=state.status))


class DeviceLinkResetResponse(DevicePanelUserResponse):
    subscription_url: str
    bot_subscription_updated: bool
    bot_subscription_changed: bool
    linked_devices_updated: int

    @classmethod
    def from_reset(cls, reset: ResetDeviceLinkDto) -> "DeviceLinkResetResponse":
        answer = DeviceLinkResetResponse(
            short_uuid=reset.short_uuid,
            panel_user_uuid=None,
            panel_user_id=reset.panel_user_id,
            traffic_limit_bytes=reset.traffic_limit_bytes,
            traffic_used_bytes=reset.traffic_used_bytes,
            anon_traffic_bytes=0,
            max_devices=reset.max_devices,
            is_anonymous=False,
            telegram_id=reset.telegram_id,
            subscription_url=reset.subscription_url,
            bot_subscription_updated=reset.subscription is not None,
            bot_subscription_changed=reset.url_changed,
            linked_devices_updated=reset.devices_updated,
        )
        if reset.subscription is None:
            return answer
        return DeviceLinkResetAccountResponse(
            **answer.model_dump(),
            current_plan=_current_plan(reset.subscription),
            subscription=_subscription(reset.subscription),
        )


class DeviceLinkResetAccountResponse(DeviceLinkResetResponse):
    current_plan: DeviceCurrentPlanResponse
    subscription: DeviceSubscriptionResponse


class DeviceLinkResetResultResponse(ResponseModel):
    success: Literal[True] = True
    data: Union[DeviceLinkResetAccountResponse, DeviceLinkResetResponse]

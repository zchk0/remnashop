from typing import Annotated, Final, Optional, Union
from uuid import UUID

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Query, Request, Response, status
from redis.asyncio import Redis

from app.core.constants import TTL_5M
from app.modules.tobevpn.api.dependencies import (
    CurrentDevice,
    limit_activation,
    limit_avatar,
    limit_by_address,
    linked_telegram_id,
    own_telegram_id,
)
from app.modules.tobevpn.api.errors import DeviceError, DeviceRoute
from app.modules.tobevpn.api.schemas import (
    ActivatePromocodeRequest,
    DeviceAccountResponse,
    DeviceActivationResponse,
    DeviceActivationResultResponse,
    DeviceCatalogueResponse,
    DeviceConfigMissingResponse,
    DeviceConfigResponse,
    DeviceCurrentAccountResponse,
    DeviceNotificationItemResponse,
    DeviceNotificationReadResponse,
    DeviceNotificationReadResultResponse,
    DeviceNotificationResultResponse,
    DeviceNotificationsResponse,
    DevicePlanResponse,
    DevicePlansResponse,
    DevicePromocodePageResponse,
    DevicePromocodeResponse,
    DevicePromocodesResponse,
    DeviceReferralPageResponse,
    DeviceReferralResponse,
    DeviceReferralsResponse,
    DeviceReferralUserResponse,
    DeviceTrafficBytesResponse,
    DeviceTrafficResponse,
    DeviceTrialConfigResponse,
    DeviceYearlyStatsResponse,
    DeviceYearlyStatsResultResponse,
    LinkedDevicesResponse,
    LinkedDevicesResultResponse,
    PanelNodeResponse,
    PanelNodesResponse,
    PanelSubscriptionInfoResponse,
    PanelSubscriptionMissingResponse,
    PanelSubscriptionResponse,
    PanelUserResponse,
    PanelUsersResponse,
    RegisterPushTokenRequest,
)
from app.modules.tobevpn.dto import (
    ActivateDevicePromocodeDto,
    DeviceNotificationRefDto,
    GetDeviceYearlyStatsDto,
    ListAppliedPromocodesDto,
    ListDeviceReferralsDto,
    RegisterPushTokenDto,
)
from app.modules.tobevpn.exceptions import (
    ActivationRequestConflictError,
    AndroidSessionRequiredError,
    DevicePanelError,
    DeviceSessionChangedError,
    DeviceTelegramError,
    DeviceUserBlockedError,
    InvalidPushTokenError,
    PromocodePendingError,
    PromocodeRefusedError,
    PushTokenConflictError,
    StatsYearOutOfRangeError,
)
from app.modules.tobevpn.usecases import (
    ActivateDevicePromocodeUseCase,
    GetDeviceAccountUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceCatalogueUseCase,
    GetDeviceNotificationUseCase,
    GetDeviceTrialConfigUseCase,
    GetDeviceYearlyStatsUseCase,
    GetPanelSubscriptionInfoUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceNotificationsUseCase,
    ListDeviceReferralsUseCase,
    ListPanelDevicesUseCase,
    ListPanelNodesUseCase,
    ListPanelUsersUseCase,
    ReadDeviceNotificationUseCase,
    RegisterPushTokenUseCase,
)

# fixed by the released apps, apart from the dashboard's page sizes
_PAGE_LIMIT: Final[int] = 100
_REFERRALS_LIMIT: Final[int] = 20
_PANEL_RETRY_AFTER_S: Final[str] = "5"
_FEED_CACHE_CONTROL: Final[str] = "private, no-store"

router = APIRouter(prefix="/api", route_class=DeviceRoute, include_in_schema=False)


def _blocked() -> DeviceError:
    return DeviceError(status.HTTP_403_FORBIDDEN, "User is blocked", code="USER_BLOCKED")


@router.get("/config")
@inject
async def get_device_config(
    request: Request,
    redis: FromDishka[Redis],
    get_device_trial_config_use_case: FromDishka[GetDeviceTrialConfigUseCase],
) -> Union[DeviceConfigResponse, DeviceConfigMissingResponse]:
    await limit_by_address(request, redis)
    config = await get_device_trial_config_use_case.execute()
    if config is None:
        return DeviceConfigMissingResponse()
    return DeviceConfigResponse(
        data=DeviceTrialConfigResponse.model_validate(config, from_attributes=True)
    )


@router.get("/device/notifications")
@inject
async def list_device_notifications(
    session: CurrentDevice,
    response: Response,
    list_device_notifications_use_case: FromDishka[ListDeviceNotificationsUseCase],
) -> DeviceNotificationsResponse:
    try:
        items = await list_device_notifications_use_case.execute(session)
    except DeviceUserBlockedError as error:
        raise _blocked() from error
    response.headers["Cache-Control"] = _FEED_CACHE_CONTROL
    return DeviceNotificationsResponse(
        data=[
            DeviceNotificationItemResponse.model_validate(item, from_attributes=True)
            for item in items
        ]
    )


@router.get("/device/notifications/{notification_id}")
@inject
async def get_device_notification(
    notification_id: UUID,
    session: CurrentDevice,
    response: Response,
    get_device_notification_use_case: FromDishka[GetDeviceNotificationUseCase],
) -> DeviceNotificationResultResponse:
    try:
        notification = await get_device_notification_use_case.execute(
            DeviceNotificationRefDto(session=session, notification_id=notification_id)
        )
    except DeviceUserBlockedError as error:
        raise _blocked() from error
    if notification is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Notification not found")
    response.headers["Cache-Control"] = _FEED_CACHE_CONTROL
    return DeviceNotificationResultResponse.from_dto(notification)


@router.post("/device/notifications/{notification_id}/read")
@inject
async def read_device_notification(
    notification_id: UUID,
    session: CurrentDevice,
    read_device_notification_use_case: FromDishka[ReadDeviceNotificationUseCase],
) -> DeviceNotificationReadResultResponse:
    try:
        read_at = await read_device_notification_use_case.execute(
            DeviceNotificationRefDto(session=session, notification_id=notification_id)
        )
    except DeviceUserBlockedError as error:
        raise _blocked() from error
    if read_at is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Notification not found")
    return DeviceNotificationReadResultResponse(
        data=DeviceNotificationReadResponse(read_at=read_at)
    )


@router.put(
    "/device/push-registration",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
@inject
async def register_push_token(
    body: RegisterPushTokenRequest,
    session: CurrentDevice,
    register_push_token_use_case: FromDishka[RegisterPushTokenUseCase],
) -> None:
    try:
        await register_push_token_use_case.execute(
            RegisterPushTokenDto(session=session, token=body.token)
        )
    except AndroidSessionRequiredError as error:
        raise DeviceError(status.HTTP_403_FORBIDDEN, "Android device session required") from error
    except InvalidPushTokenError as error:
        raise DeviceError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid Firebase registration"
        ) from error
    except PushTokenConflictError as error:
        raise DeviceError(status.HTTP_409_CONFLICT, "Firebase registration changed") from error
    except DeviceSessionChangedError as error:
        raise DeviceError(status.HTTP_401_UNAUTHORIZED, "Device session changed") from error


@router.get("/device/traffic")
async def get_device_traffic(
    session: CurrentDevice, device_id: Annotated[Optional[str], Query()] = None
) -> DeviceTrafficResponse:
    if device_id is not None and device_id != session.device_id:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "device_id does not match current device session"
        )
    return DeviceTrafficResponse(
        data=DeviceTrafficBytesResponse(anon_traffic_bytes=session.anon_traffic_bytes or 0)
    )


@router.get("/devices")
@inject
async def list_linked_devices(
    session: CurrentDevice,
    list_panel_devices_use_case: FromDishka[ListPanelDevicesUseCase],
    telegram_id: Annotated[Optional[int], Query()] = None,
) -> LinkedDevicesResultResponse:
    own_id = own_telegram_id(session, telegram_id)
    try:
        devices = await list_panel_devices_use_case.execute(own_id)
    except DevicePanelError as error:
        raise DeviceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Remnawave panel is temporarily unavailable",
            headers={"Retry-After": _PANEL_RETRY_AFTER_S},
        ) from error
    if devices is None:
        raise DeviceError(status.HTTP_403_FORBIDDEN, "telegram_id not authenticated")
    return LinkedDevicesResultResponse(data=LinkedDevicesResponse.from_dto(devices))


@router.get("/panel/nodes")
@inject
async def list_panel_nodes(
    _session: CurrentDevice, list_panel_nodes_use_case: FromDishka[ListPanelNodesUseCase]
) -> PanelNodesResponse:
    nodes = await list_panel_nodes_use_case.execute()
    return PanelNodesResponse(
        response=[PanelNodeResponse.model_validate(node, from_attributes=True) for node in nodes]
    )


@router.get("/panel/sub/{short_uuid}/info", deprecated=True)
@inject
async def get_panel_subscription_info(
    short_uuid: str,
    session: CurrentDevice,
    get_panel_subscription_info_use_case: FromDishka[GetPanelSubscriptionInfoUseCase],
) -> PanelSubscriptionInfoResponse:
    if session.short_uuid is None:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a subscription"
        )
    if short_uuid != session.short_uuid:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "short_uuid does not match current device session"
        )
    found = await get_panel_subscription_info_use_case.execute(short_uuid)
    return PanelSubscriptionInfoResponse(
        response=(
            PanelSubscriptionResponse.from_dto(found)
            if found is not None
            else PanelSubscriptionMissingResponse()
        )
    )


@router.get("/panel/user-by-telegram/{telegram_id}")
@inject
async def list_panel_users(
    telegram_id: int,
    session: CurrentDevice,
    list_panel_users_use_case: FromDishka[ListPanelUsersUseCase],
) -> PanelUsersResponse:
    users = await list_panel_users_use_case.execute(own_telegram_id(session, telegram_id))
    return PanelUsersResponse(
        response=[PanelUserResponse.model_validate(user, from_attributes=True) for user in users]
    )


@router.get("/purchase/plans")
@inject
async def list_device_plans(
    session: CurrentDevice,
    get_device_catalogue_use_case: FromDishka[GetDeviceCatalogueUseCase],
    telegram_id: Annotated[Optional[int], Query()] = None,
) -> DevicePlansResponse:
    own_id = own_telegram_id(session, telegram_id)
    catalogue = await get_device_catalogue_use_case.execute(own_id)
    if catalogue is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "User not found")
    return DevicePlansResponse(
        data=DeviceCatalogueResponse(
            telegram_id=own_id,
            effective_discount_percent=catalogue.discount_percent,
            plans=[DevicePlanResponse.from_dto(plan) for plan in catalogue.plans],
        )
    )


@router.get("/referrals")
@inject
async def list_device_referrals(
    session: CurrentDevice,
    list_device_referrals_use_case: FromDishka[ListDeviceReferralsUseCase],
    limit: Annotated[int, Query(ge=1, le=_PAGE_LIMIT)] = _REFERRALS_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DeviceReferralsResponse:
    telegram_id = linked_telegram_id(session)
    try:
        page = await list_device_referrals_use_case.execute(
            ListDeviceReferralsDto(telegram_id=telegram_id, limit=limit, offset=offset)
        )
    except DeviceTelegramError as error:
        raise DeviceError(
            status.HTTP_502_BAD_GATEWAY, "Failed to build the referral link"
        ) from error
    if page is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Current Remnashop user not found")
    return DeviceReferralsResponse(
        data=DeviceReferralPageResponse(
            referral_code=page.referral_code,
            referral_url=page.referral_url,
            referrer=(
                DeviceReferralUserResponse.model_validate(page.referrer, from_attributes=True)
                if page.referrer is not None
                else None
            ),
            total=page.total,
            referals=[
                DeviceReferralResponse.model_validate(item, from_attributes=True)
                for item in page.items
            ],
            limit=limit,
            offset=offset,
        )
    )


@router.get("/subscription/current-plan")
@inject
async def get_device_account(
    session: CurrentDevice,
    get_device_account_use_case: FromDishka[GetDeviceAccountUseCase],
) -> DeviceCurrentAccountResponse:
    telegram_id = linked_telegram_id(session)
    account = await get_device_account_use_case.execute(telegram_id)
    if account is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "User not found")
    return DeviceCurrentAccountResponse(data=DeviceAccountResponse.from_dto(telegram_id, account))


@router.get("/user/avatar", response_class=Response)
@inject
async def get_device_avatar(
    session: CurrentDevice,
    redis: FromDishka[Redis],
    get_device_avatar_use_case: FromDishka[GetDeviceAvatarUseCase],
) -> Response:
    telegram_id = linked_telegram_id(session)
    await limit_avatar(session, redis)
    try:
        photo = await get_device_avatar_use_case.execute(telegram_id)
    except DeviceTelegramError as error:
        raise DeviceError(
            status.HTTP_502_BAD_GATEWAY, "Failed to fetch Telegram profile photo"
        ) from error
    if photo is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Telegram profile photo not found")
    return Response(
        photo,
        media_type="image/jpeg",
        headers={"Cache-Control": f"private, max-age={TTL_5M}"},
    )


@router.get("/user/promocodes")
@inject
async def list_device_promocodes(
    session: CurrentDevice,
    list_applied_promocodes_use_case: FromDishka[ListAppliedPromocodesUseCase],
    limit: Annotated[int, Query(ge=1, le=_PAGE_LIMIT)] = _PAGE_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DevicePromocodesResponse:
    telegram_id = linked_telegram_id(session)
    history = await list_applied_promocodes_use_case.execute(
        ListAppliedPromocodesDto(telegram_id=telegram_id, limit=limit, offset=offset)
    )
    if history is None:
        raise DeviceError(
            status.HTTP_404_NOT_FOUND, {"code": "USER_NOT_FOUND", "message": "User not found"}
        )
    return DevicePromocodesResponse(
        data=DevicePromocodePageResponse(
            telegram_id=telegram_id,
            total=history.total,
            limit=limit,
            offset=offset,
            promocodes=[
                DevicePromocodeResponse.model_validate(item, from_attributes=True)
                for item in history.items
            ],
        )
    )


@router.post("/user/promocodes/activate")
@inject
async def activate_device_promocode(
    body: ActivatePromocodeRequest,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    activate_device_promocode_use_case: FromDishka[ActivateDevicePromocodeUseCase],
) -> DeviceActivationResultResponse:
    telegram_id = linked_telegram_id(session)
    await limit_activation(session, redis)
    try:
        activation = await activate_device_promocode_use_case.execute(
            ActivateDevicePromocodeDto(
                telegram_id=telegram_id, code=body.code, request_id=body.request_id
            )
        )
    except ActivationRequestConflictError as error:
        raise DeviceError(
            status.HTTP_409_CONFLICT,
            {
                "code": "PROMOCODE_REQUEST_ID_CONFLICT",
                "message": "request_id was already used for another promocode activation",
            },
        ) from error
    except PromocodeRefusedError as error:
        raise DeviceError(
            status.HTTP_400_BAD_REQUEST,
            {
                "code": "PROMOCODE_INVALID",
                "message": "Promocode is invalid, unavailable, or already activated",
            },
        ) from error
    except PromocodePendingError as error:
        raise DeviceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Activation not confirmed. Retry with the same request_id.",
            code="PROMOCODE_TIMEOUT",
        ) from error
    if activation is None:
        raise DeviceError(
            status.HTTP_404_NOT_FOUND, {"code": "USER_NOT_FOUND", "message": "User not found"}
        )
    return DeviceActivationResultResponse(
        data=DeviceActivationResponse.model_validate(activation, from_attributes=True)
    )


@router.get("/user/stats/yearly")
@inject
async def get_device_yearly_stats(
    session: CurrentDevice,
    response: Response,
    get_device_yearly_stats_use_case: FromDishka[GetDeviceYearlyStatsUseCase],
    year: Annotated[Optional[int], Query()] = None,
) -> DeviceYearlyStatsResultResponse:
    telegram_id = linked_telegram_id(session)
    try:
        stats = await get_device_yearly_stats_use_case.execute(
            GetDeviceYearlyStatsDto(telegram_id=telegram_id, year=year)
        )
    except StatsYearOutOfRangeError as error:
        raise DeviceError(status.HTTP_400_BAD_REQUEST, str(error)) from error
    if stats is None:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Current Remnashop user not found")
    response.headers["Cache-Control"] = _FEED_CACHE_CONTROL
    return DeviceYearlyStatsResultResponse(data=DeviceYearlyStatsResponse.from_dto(stats))

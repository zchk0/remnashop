from typing import Annotated, Final, Optional, Union
from uuid import UUID

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Query, Request, Response, status
from redis.asyncio import Redis

from app.core.constants import TTL_5M
from app.core.error_codes import ErrorCode
from app.modules.tobevpn.api.dependencies import (
    CurrentDevice,
    check_own_device,
    check_own_link,
    limit_activation,
    limit_avatar,
    limit_by_address,
    limit_link_reset,
    limit_referrer_errors,
    limit_sign_in,
    limit_trial,
    linked_telegram_id,
    own_telegram_id,
)
from app.modules.tobevpn.api.errors import DeviceError, DeviceRoute, LocalizedDeviceErrorDetail
from app.modules.tobevpn.api.schemas import (
    NO_NUL,
    ActivatePromocodeRequest,
    AssignReferrerRequest,
    BootstrapDeviceRequest,
    ConfirmTvPairingRequest,
    CreateTvPairingRequest,
    DeviceAccountResponse,
    DeviceActivationResponse,
    DeviceActivationResultResponse,
    DeviceCatalogueResponse,
    DeviceConfigMissingResponse,
    DeviceConfigResponse,
    DeviceCurrentAccountResponse,
    DeviceDoneResponse,
    DeviceLinkResetResponse,
    DeviceLinkResetResultResponse,
    DeviceNotificationItemResponse,
    DeviceNotificationReadResponse,
    DeviceNotificationReadResultResponse,
    DeviceNotificationResultResponse,
    DeviceNotificationsResponse,
    DevicePanelUserResponse,
    DevicePanelUserResultResponse,
    DevicePlanResponse,
    DevicePlansResponse,
    DevicePromocodePageResponse,
    DevicePromocodeResponse,
    DevicePromocodesResponse,
    DeviceReferralPageResponse,
    DeviceReferralResponse,
    DeviceReferralsResponse,
    DeviceReferralUserResponse,
    DeviceReferrerResponse,
    DeviceReferrerResultResponse,
    DeviceRefusalResponse,
    DeviceRegistrationClosedResponse,
    DeviceSessionResponse,
    DeviceSessionResultResponse,
    DeviceSignInStatusResponse,
    DeviceSignInStatusResultResponse,
    DeviceSignInTokenResponse,
    DeviceSignInTokenResultResponse,
    DeviceTrafficBytesResponse,
    DeviceTrafficResponse,
    DeviceTrialConfigResponse,
    DeviceUnlinkedResponse,
    DeviceUnlinkedResultResponse,
    DeviceYearlyStatsResponse,
    DeviceYearlyStatsResultResponse,
    EnsureDeviceUserRequest,
    LinkedDevicesResponse,
    LinkedDevicesResultResponse,
    PanelNodeResponse,
    PanelNodesResponse,
    PanelSubscriptionInfoResponse,
    PanelSubscriptionMissingResponse,
    PanelSubscriptionResponse,
    PanelUserResponse,
    PanelUsersResponse,
    RefreshDeviceRequest,
    RegisterDeviceRequest,
    RegisterPushTokenRequest,
    RequestDeviceSignInRequest,
    SaveDeviceEmailRequest,
    TvPairingCodeResponse,
    TvPairingCodeResultResponse,
    TvPairingStateResultResponse,
    UnlinkDeviceRequest,
)
from app.modules.tobevpn.dto import (
    ActivateDevicePromocodeDto,
    BootstrapDeviceDto,
    ConfirmTvPairingDto,
    DeviceNotificationRefDto,
    DeviceReferrerDto,
    DeviceTrialRefusal,
    GetDeviceYearlyStatsDto,
    ListAppliedPromocodesDto,
    ListDeviceReferralsDto,
    ReferrerRefusal,
    RegisterDeviceDto,
    RegisterPushTokenDto,
    RequestDeviceSignInDto,
    SaveDeviceEmailDto,
    UnlinkDeviceDto,
)
from app.modules.tobevpn.exceptions import (
    ActivationRequestConflictError,
    AndroidSessionRequiredError,
    DeviceEmailNotSavedError,
    DeviceLimitReachedError,
    DeviceLinkedElsewhereError,
    DeviceNotLinkedError,
    DevicePanelError,
    DeviceProfileMissingError,
    DeviceSessionChangedError,
    DeviceTelegramError,
    DeviceTrialRefusedError,
    DeviceUserBlockedError,
    InvalidPushTokenError,
    PairingCodeExpiredError,
    PairingCodeNotFoundError,
    PairingCodeUsedError,
    PanelUserMismatchError,
    PromocodePendingError,
    PromocodeRefusedError,
    PushTokenConflictError,
    ReferrerRefusedError,
    RefreshTokenInvalidError,
    SignInTokenTakenError,
    StatsYearOutOfRangeError,
)
from app.modules.tobevpn.sign_in_codes import PAIRING_LIFETIME
from app.modules.tobevpn.usecases import (
    ActivateDevicePromocodeUseCase,
    AssignDeviceReferrerUseCase,
    BootstrapDeviceUseCase,
    CloseDeviceSessionUseCase,
    ConfirmTvPairingUseCase,
    CreateTvPairingUseCase,
    EnsureDeviceUserUseCase,
    GetDeviceAccountUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceCatalogueUseCase,
    GetDeviceNotificationUseCase,
    GetDeviceSignInUseCase,
    GetDeviceTrialConfigUseCase,
    GetDeviceYearlyStatsUseCase,
    GetPanelSubscriptionInfoUseCase,
    GetTvPairingUseCase,
    HasDeviceReferrerUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceNotificationsUseCase,
    ListDeviceReferralsUseCase,
    ListPanelDevicesUseCase,
    ListPanelNodesUseCase,
    ListPanelUsersUseCase,
    ReadDeviceNotificationUseCase,
    RefreshDeviceSessionUseCase,
    RegisterDeviceUseCase,
    RegisterPushTokenUseCase,
    RequestDeviceSignInUseCase,
    ResetDeviceLinkUseCase,
    SaveDeviceEmailUseCase,
    UnlinkDeviceUseCase,
)

# fixed by the released apps, apart from the dashboard's page sizes
_PAGE_LIMIT: Final[int] = 100
_REFERRALS_LIMIT: Final[int] = 20
_PANEL_RETRY_AFTER_S: Final[str] = "5"
_FEED_CACHE_CONTROL: Final[str] = "private, no-store"

# Only public messages go to devices. Domain exceptions may contain customer data.
_PROMOCODE_REFUSALS: Final[dict[Optional[ErrorCode], tuple[str, str, str]]] = {
    None: (
        "PROMOCODE_INVALID",
        "Промокод недействителен, недоступен или уже использован.",
        "Promocode is invalid, unavailable, or already activated",
    ),
    ErrorCode.PROMOCODE_NOT_FOUND: (
        "PROMOCODE_NOT_FOUND",
        "Промокод не найден.",
        "Promocode not found",
    ),
    ErrorCode.PROMOCODE_EXPIRED: (
        "PROMOCODE_EXPIRED",
        "Срок действия промокода истёк.",
        "Promocode expired",
    ),
    ErrorCode.PROMOCODE_ALREADY_ACTIVATED: (
        "PROMOCODE_ALREADY_ACTIVATED",
        "Вы уже активировали этот промокод.",
        "Promocode already activated",
    ),
    ErrorCode.PROMOCODE_DISCOUNT_NOT_BETTER: (
        "PROMOCODE_DISCOUNT_NOT_BETTER",
        "Промокод не применён. Ваша текущая скидка больше.",
        "Your current discount is already higher",
    ),
    ErrorCode.PROMOCODE_LIMIT_REACHED: (
        "PROMOCODE_NOT_AVAILABLE",
        "Лимит активаций промокода исчерпан.",
        "Activation limit reached",
    ),
    ErrorCode.PROMOCODE_NEW_USERS_ONLY: (
        "PROMOCODE_NOT_AVAILABLE",
        "Промокод доступен только новым пользователям.",
        "New users only",
    ),
    ErrorCode.PROMOCODE_EXISTING_USERS_ONLY: (
        "PROMOCODE_NOT_AVAILABLE",
        "Промокод доступен только действующим клиентам.",
        "Existing users only",
    ),
    ErrorCode.TARGET_SUBSCRIPTION_REQUIRED: (
        "PROMOCODE_NOT_AVAILABLE",
        "Для этого промокода нужна активная подписка.",
        "Active subscription required",
    ),
    ErrorCode.TARGET_SUBSCRIPTION_NOT_ACTIVE: (
        "PROMOCODE_NOT_AVAILABLE",
        "Для этого промокода нужна активная подписка.",
        "Active subscription required",
    ),
    ErrorCode.SUBSCRIPTION_UNLIMITED: (
        "PROMOCODE_NOT_AVAILABLE",
        "У вас уже нет ограничения, которое снимает этот промокод.",
        "Already unlimited",
    ),
    ErrorCode.PROMOCODE_PLAN_NOT_ALLOWED: (
        "PROMOCODE_PLAN_NOT_ALLOWED",
        "Этот промокод не действует на вашем тарифе.",
        "Promocode is not valid for this plan",
    ),
    ErrorCode.PROMOCODE_ONE_PURCHASE_ONLY: (
        "PROMOCODE_ONE_PURCHASE_ONLY",
        "Промокод доступен только тем, кто совершил ровно одну покупку.",
        "Exactly one purchase required",
    ),
    ErrorCode.TRIAL_NOT_AVAILABLE: (
        "TRIAL_NOT_AVAILABLE",
        "Пробная подписка вам недоступна.",
        "Trial is not available",
    ),
    ErrorCode.PLAN_NOT_AVAILABLE: (
        "PLAN_NOT_AVAILABLE",
        "Тариф по этому промокоду вам недоступен.",
        "Reward plan is not available",
    ),
    ErrorCode.SUBSCRIPTION_LIMIT_REACHED: (
        "SUBSCRIPTION_LIMIT_REACHED",
        "Достигнут лимит подписок.",
        "Subscription limit reached",
    ),
}
_TRIAL_REFUSALS: Final[dict[DeviceTrialRefusal, str]] = {
    DeviceTrialRefusal.PANEL_USER_NOT_FOUND: "Device is linked but panel user was not found",
    DeviceTrialRefusal.REGISTRATION_CLOSED: "Registration is closed",
    DeviceTrialRefusal.REGISTRATION_INVITE_ONLY: "Registration requires an invitation",
    DeviceTrialRefusal.TRIAL_NOT_CONFIGURED: "Trial plan is not configured",
    DeviceTrialRefusal.NOT_CREATED: "Failed to create user",
}
# the apps tell these two apart by the code
_REGISTRATION_REFUSALS: Final[frozenset[DeviceTrialRefusal]] = frozenset(
    {DeviceTrialRefusal.REGISTRATION_CLOSED, DeviceTrialRefusal.REGISTRATION_INVITE_ONLY}
)
_REFERRER_REFUSALS: Final[dict[ReferrerRefusal, tuple[int, str]]] = {
    ReferrerRefusal.USER_NOT_FOUND: (
        status.HTTP_404_NOT_FOUND,
        "Current Remnashop user not found",
    ),
    ReferrerRefusal.REFERRER_NOT_FOUND: (status.HTTP_404_NOT_FOUND, "Referrer not found"),
    ReferrerRefusal.SELF: (status.HTTP_409_CONFLICT, "A user cannot refer themselves"),
    ReferrerRefusal.ALREADY_ASSIGNED: (
        status.HTTP_409_CONFLICT,
        "A different referrer is already assigned",
    ),
    ReferrerRefusal.PROGRAM_DISABLED: (status.HTTP_409_CONFLICT, "Referral program is disabled"),
    ReferrerRefusal.CYCLE: (
        status.HTTP_409_CONFLICT,
        "The referrer would create a referral cycle",
    ),
    ReferrerRefusal.NOT_ASSIGNED: (status.HTTP_409_CONFLICT, "Unable to assign referrer"),
}

router = APIRouter(prefix="/api", route_class=DeviceRoute, include_in_schema=False)


def _blocked() -> DeviceError:
    return DeviceError(status.HTTP_403_FORBIDDEN, "User is blocked", code="USER_BLOCKED")


def _panel_silent() -> DeviceError:
    return DeviceError(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Remnawave panel is temporarily unavailable",
        headers={"Retry-After": _PANEL_RETRY_AFTER_S},
    )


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


@router.post("/auth/request")
@inject
async def request_device_sign_in(
    body: RequestDeviceSignInRequest,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    request_device_sign_in_use_case: FromDishka[RequestDeviceSignInUseCase],
) -> DeviceSignInTokenResultResponse:
    await limit_sign_in(session, redis, "sign-in")
    check_own_device(session, body.device_id)
    try:
        token = await request_device_sign_in_use_case.execute(
            RequestDeviceSignInDto(
                session=session,
                token=body.auth_token,
                panel_user_uuid=body.panel_user_uuid,
                panel_user_id=body.panel_user_id,
            )
        )
    except DevicePanelError as error:
        raise _panel_silent() from error
    except PanelUserMismatchError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Panel user does not belong to this device"
        ) from error
    except SignInTokenTakenError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Auth token belongs to a different session"
        ) from error
    return DeviceSignInTokenResultResponse(data=DeviceSignInTokenResponse(auth_token=token))


@router.get("/auth/status")
@inject
async def get_device_sign_in(
    request: Request,
    redis: FromDishka[Redis],
    get_device_sign_in_use_case: FromDishka[GetDeviceSignInUseCase],
    token: Annotated[str, Query(pattern=NO_NUL)],
) -> Union[DeviceSignInStatusResultResponse, DeviceRefusalResponse]:
    await limit_by_address(request, redis)
    sign_in = await get_device_sign_in_use_case.execute(token)
    if sign_in is None:
        return DeviceRefusalResponse(message="Token not found")
    return DeviceSignInStatusResultResponse(
        data=DeviceSignInStatusResponse.model_validate(sign_in, from_attributes=True)
    )


@router.post("/tv/pair/create")
@inject
async def create_tv_pairing(
    body: CreateTvPairingRequest,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    create_tv_pairing_use_case: FromDishka[CreateTvPairingUseCase],
) -> TvPairingCodeResultResponse:
    await limit_sign_in(session, redis, "tv-create")
    check_own_device(session, body.device_id)
    code = await create_tv_pairing_use_case.execute(session)
    return TvPairingCodeResultResponse(
        data=TvPairingCodeResponse(code=code, expires_in=int(PAIRING_LIFETIME.total_seconds()))
    )


@router.post("/tv/pair/confirm")
@inject
async def confirm_tv_pairing(
    body: ConfirmTvPairingRequest,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    confirm_tv_pairing_use_case: FromDishka[ConfirmTvPairingUseCase],
) -> Union[DeviceDoneResponse, DeviceRefusalResponse]:
    await limit_sign_in(session, redis, "tv-confirm")
    telegram_id = own_telegram_id(session, body.telegram_id)
    try:
        await confirm_tv_pairing_use_case.execute(
            ConfirmTvPairingDto(session=session, telegram_id=telegram_id, code=body.code)
        )
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceProfileMissingError as error:
        raise DeviceError(status.HTTP_403_FORBIDDEN, "telegram_id not authenticated") from error
    except DeviceNotLinkedError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a Telegram user"
        ) from error
    except PairingCodeNotFoundError as error:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Pairing code not found") from error
    except PairingCodeUsedError as error:
        raise DeviceError(status.HTTP_409_CONFLICT, "Pairing code already used") from error
    except PairingCodeExpiredError as error:
        raise DeviceError(status.HTTP_410_GONE, "Pairing code expired") from error
    except DeviceLimitReachedError as error:
        return DeviceRefusalResponse(message=str(error))
    return DeviceDoneResponse()


@router.get("/tv/pair/status")
@inject
async def get_tv_pairing(
    request: Request,
    redis: FromDishka[Redis],
    get_tv_pairing_use_case: FromDishka[GetTvPairingUseCase],
    code: Annotated[str, Query(pattern=NO_NUL)],
) -> Union[TvPairingStateResultResponse, DeviceRefusalResponse]:
    await limit_by_address(request, redis)
    state = await get_tv_pairing_use_case.execute(code)
    if state is None:
        return DeviceRefusalResponse(message="Pairing code not found")
    return TvPairingStateResultResponse.from_dto(state)


@router.post("/device/bootstrap")
@inject
async def bootstrap_device(
    body: BootstrapDeviceRequest,
    request: Request,
    redis: FromDishka[Redis],
    bootstrap_device_use_case: FromDishka[BootstrapDeviceUseCase],
) -> DeviceSessionResultResponse:
    await limit_by_address(request, redis)
    issued = await bootstrap_device_use_case.execute(
        BootstrapDeviceDto(
            device_id=body.device_id,
            platform=body.platform,
            integrity_token=body.integrity_token,
        )
    )
    return DeviceSessionResultResponse(data=DeviceSessionResponse.from_dto(issued))


@router.post("/device/refresh")
@inject
async def refresh_device_session(
    body: RefreshDeviceRequest,
    request: Request,
    redis: FromDishka[Redis],
    refresh_device_session_use_case: FromDishka[RefreshDeviceSessionUseCase],
) -> DeviceSessionResultResponse:
    await limit_by_address(request, redis)
    try:
        issued = await refresh_device_session_use_case.execute(body.refresh_token)
    except RefreshTokenInvalidError as error:
        raise DeviceError(
            status.HTTP_401_UNAUTHORIZED, "Invalid or expired refresh token"
        ) from error
    return DeviceSessionResultResponse(data=DeviceSessionResponse.from_dto(issued))


@router.post("/device/logout")
@inject
async def close_device_session(
    session: CurrentDevice,
    close_device_session_use_case: FromDishka[CloseDeviceSessionUseCase],
) -> DeviceDoneResponse:
    await close_device_session_use_case.execute(session)
    return DeviceDoneResponse()


@router.post("/device/register")
@inject
async def register_device(
    body: RegisterDeviceRequest,
    session: CurrentDevice,
    register_device_use_case: FromDishka[RegisterDeviceUseCase],
) -> Union[DeviceDoneResponse, DeviceRefusalResponse]:
    check_own_device(session, body.device_id)
    telegram_id = own_telegram_id(session, body.telegram_id)
    try:
        await register_device_use_case.execute(
            RegisterDeviceDto(
                session=session,
                telegram_id=telegram_id,
                device_name=body.device_name,
                device_type=body.device_type,
                platform=body.platform,
            )
        )
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceProfileMissingError as error:
        raise DeviceError(status.HTTP_403_FORBIDDEN, "telegram_id not authenticated") from error
    except DeviceNotLinkedError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a Telegram user"
        ) from error
    except DeviceLimitReachedError as error:
        return DeviceRefusalResponse(message=str(error))
    return DeviceDoneResponse()


@router.post("/device/unlink")
@inject
async def unlink_device(
    body: UnlinkDeviceRequest,
    session: CurrentDevice,
    unlink_device_use_case: FromDishka[UnlinkDeviceUseCase],
) -> DeviceUnlinkedResultResponse:
    telegram_id = own_telegram_id(session, body.telegram_id)
    try:
        unlinked = await unlink_device_use_case.execute(
            UnlinkDeviceDto(
                session=session,
                telegram_id=telegram_id,
                device_id=body.device_id if body.device_id is not None else session.device_id,
                reset_subscription=body.reset_subscription,
            )
        )
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceProfileMissingError as error:
        raise DeviceError(status.HTTP_403_FORBIDDEN, "telegram_id not authenticated") from error
    except DeviceNotLinkedError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Device is not linked to current Telegram user"
        ) from error
    except DeviceLinkedElsewhereError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Device is linked to another Telegram user"
        ) from error
    return DeviceUnlinkedResultResponse(data=DeviceUnlinkedResponse.from_dto(unlinked))


@router.post("/device/ensure-user")
@inject
async def ensure_device_user(
    body: EnsureDeviceUserRequest,
    request: Request,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    ensure_device_user_use_case: FromDishka[EnsureDeviceUserUseCase],
) -> Union[DevicePanelUserResultResponse, DeviceRegistrationClosedResponse, DeviceRefusalResponse]:
    await limit_trial(request, redis)
    check_own_device(session, body.device_id)
    try:
        user = await ensure_device_user_use_case.execute(session)
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceTrialRefusedError as error:
        message = _TRIAL_REFUSALS[error.reason]
        if error.reason in _REGISTRATION_REFUSALS:
            return DeviceRegistrationClosedResponse(message=message, code=error.reason)
        return DeviceRefusalResponse(message=message)
    return DevicePanelUserResultResponse(data=DevicePanelUserResponse.from_dto(user))


@router.post("/device/save-email")
@inject
async def save_device_email(
    body: SaveDeviceEmailRequest,
    session: CurrentDevice,
    save_device_email_use_case: FromDishka[SaveDeviceEmailUseCase],
) -> Union[DeviceDoneResponse, DeviceRefusalResponse]:
    try:
        await save_device_email_use_case.execute(
            SaveDeviceEmailDto(
                session=session,
                email=body.email,
                panel_user_uuid=body.panel_user_uuid,
                panel_user_id=body.panel_user_id,
            )
        )
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceProfileMissingError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session has no panel user"
        ) from error
    except PanelUserMismatchError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, f"{error.field} does not match current device session"
        ) from error
    except DeviceEmailNotSavedError as error:
        return DeviceRefusalResponse(message=str(error))
    return DeviceDoneResponse()


@router.post("/device/referrer")
@inject
async def assign_device_referrer(
    body: AssignReferrerRequest,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    has_device_referrer_use_case: FromDishka[HasDeviceReferrerUseCase],
    assign_device_referrer_use_case: FromDishka[AssignDeviceReferrerUseCase],
) -> DeviceReferrerResultResponse:
    data = DeviceReferrerDto(
        telegram_id=linked_telegram_id(session), referrer_telegram_id=body.referrer_id
    )
    is_created = not await has_device_referrer_use_case.execute(data)
    if is_created:
        try:
            async with limit_referrer_errors(data.telegram_id, redis):
                await assign_device_referrer_use_case.execute(data)
        except ReferrerRefusedError as error:
            status_code, detail = _REFERRER_REFUSALS[error.reason]
            raise DeviceError(status_code, detail) from error
    return DeviceReferrerResultResponse(
        data=DeviceReferrerResponse(referrer_id=body.referrer_id, created=is_created)
    )


@router.get("/device/traffic")
async def get_device_traffic(
    session: CurrentDevice, device_id: Annotated[Optional[str], Query()] = None
) -> DeviceTrafficResponse:
    check_own_device(session, device_id)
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
        raise _panel_silent() from error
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
    check_own_link(session, short_uuid)
    found = await get_panel_subscription_info_use_case.execute(short_uuid)
    return PanelSubscriptionInfoResponse(
        response=(
            PanelSubscriptionResponse.from_dto(found)
            if found is not None
            else PanelSubscriptionMissingResponse()
        )
    )


# installed apps may still call it /revoke
@router.post("/panel/sub/{short_uuid}/revoke")
@router.post("/panel/sub/{short_uuid}/reset")
@inject
async def reset_device_link(
    short_uuid: str,
    session: CurrentDevice,
    redis: FromDishka[Redis],
    reset_device_link_use_case: FromDishka[ResetDeviceLinkUseCase],
) -> DeviceLinkResetResultResponse:
    await limit_link_reset(session, redis)
    check_own_link(session, short_uuid)
    try:
        reset = await reset_device_link_use_case.execute(session)
    except DevicePanelError as error:
        raise _panel_silent() from error
    except DeviceProfileMissingError as error:
        raise DeviceError(status.HTTP_404_NOT_FOUND, "Panel user not found") from error
    except DeviceNotLinkedError as error:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "short_uuid does not match current device session"
        ) from error
    return DeviceLinkResetResultResponse(data=DeviceLinkResetResponse.from_reset(reset))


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
            effective_discount_percent=history.discount_percent,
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
        code, ru, en = _PROMOCODE_REFUSALS.get(error.code, _PROMOCODE_REFUSALS[None])
        raise DeviceError(
            status.HTTP_400_BAD_REQUEST,
            LocalizedDeviceErrorDetail(code=code, message=ru, translations={"ru": ru, "en": en}),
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

from typing import Annotated, Final, Optional, Union

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Query, Request, Response, status
from redis.asyncio import Redis

from app.core.constants import TTL_5M
from app.modules.tobevpn.api.dependencies import (
    CurrentDevice,
    limit_avatar,
    limit_by_address,
    linked_telegram_id,
)
from app.modules.tobevpn.api.errors import DeviceError, DeviceRoute
from app.modules.tobevpn.api.schemas import (
    DeviceAccountResponse,
    DeviceCatalogueResponse,
    DeviceConfigMissingResponse,
    DeviceConfigResponse,
    DeviceCurrentAccountResponse,
    DevicePlanResponse,
    DevicePlansResponse,
    DevicePromocodePageResponse,
    DevicePromocodeResponse,
    DevicePromocodesResponse,
    DeviceReferralPageResponse,
    DeviceReferralResponse,
    DeviceReferralsResponse,
    DeviceReferralUserResponse,
    DeviceTrialConfigResponse,
)
from app.modules.tobevpn.dto import ListAppliedPromocodesDto, ListDeviceReferralsDto
from app.modules.tobevpn.exceptions import DeviceTelegramError
from app.modules.tobevpn.usecases import (
    GetDeviceAccountUseCase,
    GetDeviceAvatarUseCase,
    GetDeviceCatalogueUseCase,
    GetDeviceTrialConfigUseCase,
    ListAppliedPromocodesUseCase,
    ListDeviceReferralsUseCase,
)

# fixed by the released apps, apart from the dashboard's page sizes
_PAGE_LIMIT: Final[int] = 100
_REFERRALS_LIMIT: Final[int] = 20

router = APIRouter(prefix="/api", route_class=DeviceRoute, include_in_schema=False)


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


@router.get("/purchase/plans")
@inject
async def list_device_plans(
    session: CurrentDevice,
    get_device_catalogue_use_case: FromDishka[GetDeviceCatalogueUseCase],
    telegram_id: Annotated[Optional[int], Query()] = None,
) -> DevicePlansResponse:
    own_id = linked_telegram_id(session)
    if telegram_id is not None and telegram_id != own_id:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "telegram_id does not match current device session"
        )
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

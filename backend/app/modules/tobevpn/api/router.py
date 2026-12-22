from typing import Annotated, Final

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Query, status

from app.modules.tobevpn.api.dependencies import CurrentDevice, linked_telegram_id
from app.modules.tobevpn.api.errors import DeviceError, DeviceRoute
from app.modules.tobevpn.api.schemas import (
    DevicePromocodePageResponse,
    DevicePromocodeResponse,
    DevicePromocodesResponse,
)
from app.modules.tobevpn.dto import ListAppliedPromocodesDto
from app.modules.tobevpn.usecases import ListAppliedPromocodesUseCase

# fixed by the released apps, apart from the dashboard's page sizes
_PAGE_LIMIT: Final[int] = 100

router = APIRouter(prefix="/api", route_class=DeviceRoute, include_in_schema=False)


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

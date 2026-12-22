from typing import Optional

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import AppliedPromocodesDto, ListAppliedPromocodesDto
from app.modules.tobevpn.repository import DevicePromocodeRepository


class ListAppliedPromocodesUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(self, promocodes: DevicePromocodeRepository, uow: UnitOfWork) -> None:
        self._promocodes = promocodes
        self._uow = uow

    async def execute(self, data: ListAppliedPromocodesDto) -> Optional[AppliedPromocodesDto]:
        async with self._uow:
            user_id = await self._promocodes.find_user_id(data.telegram_id)
            if user_id is None:
                return None
            items, total = await self._promocodes.list_applied(
                user_id, limit=data.limit, offset=data.offset
            )
        return AppliedPromocodesDto(items=items, total=total)

from typing import Optional

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.catalogue import discount_percent
from app.modules.tobevpn.dto import AppliedPromocodesDto, ListAppliedPromocodesDto
from app.modules.tobevpn.repository import DevicePromocodeRepository
from app.modules.users import GetCurrentUserUseCase, UserRepository


class ListAppliedPromocodesUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(
        self,
        users: UserRepository,
        promocodes: DevicePromocodeRepository,
        get_current_user_use_case: GetCurrentUserUseCase,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._promocodes = promocodes
        self._get_current_user_use_case = get_current_user_use_case
        self._uow = uow

    async def execute(self, data: ListAppliedPromocodesDto) -> Optional[AppliedPromocodesDto]:
        async with self._uow:
            user = await self._users.find_by_telegram_id(data.telegram_id)
            if user is None or user.deleted_at is not None:
                return None
            items, total = await self._promocodes.list_applied(
                user.id, limit=data.limit, offset=data.offset
            )
            # without the discount of an ended promocode, as checkout charges
            user = await self._get_current_user_use_case(user, None)
        return AppliedPromocodesDto(
            items=items, total=total, discount_percent=discount_percent(user)
        )

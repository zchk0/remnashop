from typing import Optional

from app.core.db.uow import UnitOfWork
from app.core.security.permissions import Permission
from app.core.usecase import UseCase
from app.modules.tobevpn.repository import DeviceSubscriptionRepository
from app.modules.users import UserDto


class GetCurrentSubscriptionUseCase(UseCase[None, Optional[int], UserDto]):
    """Id of the subscription the apps show, so a link from them acts on the same one."""

    required_permission = Permission.PUBLIC

    def __init__(self, device_subscriptions: DeviceSubscriptionRepository, uow: UnitOfWork) -> None:
        self._device_subscriptions = device_subscriptions
        self._uow = uow

    async def _execute(self, actor: UserDto, data: None) -> Optional[int]:
        async with self._uow:
            current = await self._device_subscriptions.find_current(actor.id)
        return current.id if current is not None else None

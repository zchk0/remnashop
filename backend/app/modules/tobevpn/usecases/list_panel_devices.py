from typing import Optional

from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.modules.subscriptions import DeviceNameRepository, panel_users_where
from app.modules.tobevpn.dto import PanelDeviceDto, PanelDevicesDto
from app.modules.tobevpn.panel import panel_read
from app.modules.tobevpn.repository import DeviceSubscriptionRepository
from app.modules.users import UserRepository


class ListPanelDevicesUseCase:
    """Devices of the customer's first panel profile, None when the panel has none."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        users: UserRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        device_names: DeviceNameRepository,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._users = users
        self._device_subscriptions = device_subscriptions
        self._device_names = device_names
        self._uow = uow

    async def execute(self, telegram_id: int) -> Optional[PanelDevicesDto]:
        async with panel_read("devices"):
            profiles = await panel_users_where(self._remnawave_sdk, telegram_id=telegram_id)
            if not profiles:
                return None
            profile = profiles[0]
            listed = await self._remnawave_sdk.hwid.get_hwid_user(profile.id)
        names = await self._names(telegram_id, profile.id)
        return PanelDevicesDto(
            limit=profile.hwid_device_limit or 0,
            items=[
                PanelDeviceDto(device=device, name=names.get(device.hwid))
                for device in listed.devices
            ],
        )

    async def _names(self, telegram_id: int, panel_user_id: int) -> dict[str, str]:
        async with self._uow:
            user = await self._users.find_by_telegram_id(telegram_id)
            if user is None or user.deleted_at is not None:
                return {}
            current = await self._device_subscriptions.find_current(user.id)
            # names belong to one subscription, the first profile may be another's
            if current is None or current.remnawave_user_id != panel_user_id:
                return {}
            return await self._device_names.names_for(current.id)

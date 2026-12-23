from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.device_binder import DeviceBinder
from app.modules.tobevpn.dto import BindDeviceDto, RegisterDeviceDto
from app.modules.tobevpn.exceptions import (
    DeviceLimitReachedError,
    DeviceNotLinkedError,
    DeviceProfileMissingError,
)
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_profile, panel_call


class RegisterDeviceUseCase:
    """Repeated by the apps on every start: names the device and refreshes its panel user."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        linked_devices: LinkedDeviceRepository,
        device_binder: DeviceBinder,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._linked_devices = linked_devices
        self._device_binder = device_binder
        self._uow = uow

    async def execute(self, data: RegisterDeviceDto) -> None:
        device_id = data.session.device_id
        async with panel_call("the customer's profile", share=0.6):
            profile = await find_profile(self._remnawave_sdk, data.telegram_id)
        if profile is None:
            raise DeviceProfileMissingError
        limit = profile.hwid_device_limit or 0
        others = await self._device_binder.count_others(profile, device_id)
        # None: the device is linked already and the panel enforces the limit itself
        if limit > 0 and others is not None and others >= limit:
            raise DeviceLimitReachedError(limit)

        async with self._uow:
            await self._linked_devices.lock_account(data.telegram_id)
            device = await self._linked_devices.find_for_update(device_id)
            # unlinked while the panel was answering
            if device is None or device.telegram_id != data.telegram_id:
                raise DeviceNotLinkedError
            current = BindDeviceDto(
                device_id=device_id,
                panel_user_id=device.panel_user_id or 0,
                short_uuid=device.short_uuid or "",
                device_name=device.device_name,
                device_type=device.device_type,
                platform=device.platform,
            )
            name, kind = data.device_name, data.device_type
            platform = data.platform or data.session.platform
            wanted = BindDeviceDto(
                device_id=device_id,
                panel_user_id=profile.id,
                short_uuid=profile.short_uuid,
                device_name=device.device_name if name is None else name,
                device_type=device.device_type if kind is None else kind,
                platform=device.platform if platform is None else platform,
            )
            if wanted != current:
                await self._linked_devices.bind(wanted)

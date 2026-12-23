from typing import Optional

from remnapy import RemnawaveSDK
from remnapy.models import UserResponseDto

from app.modules.tobevpn.exceptions import DeviceLimitReachedError, DevicePanelError
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import panel_call


class DeviceBinder:
    """Gives a device to a Telegram account within the account's device limit."""

    def __init__(self, remnawave_sdk: RemnawaveSDK, linked_devices: LinkedDeviceRepository) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._linked_devices = linked_devices

    async def count_others(self, profile: UserResponseDto, device_id: str) -> Optional[int]:
        """The account's other devices in the panel; None when it keeps silent. Calls the panel."""
        if not profile.hwid_device_limit:
            return 0
        try:
            async with panel_call("devices", share=0.4):
                listed = await self._remnawave_sdk.hwid.get_hwid_user(profile.id)
        except DevicePanelError:
            return None
        return sum(device.hwid != device_id for device in listed.devices)

    async def bind(
        self, device_id: str, telegram_id: int, profile: UserResponseDto, others: Optional[int]
    ) -> None:
        """Inside the caller's transaction, after `lock_account`."""
        limit = profile.hwid_device_limit or 0
        if limit > 0:
            if others is None:
                device = await self._linked_devices.find(device_id)
                # the panel enforces the limit itself on a device it already knows
                if device is None or device.telegram_id != telegram_id:
                    others = await self._linked_devices.count_linked(
                        telegram_id, except_device_id=device_id
                    )
            if others is not None and others >= limit:
                raise DeviceLimitReachedError(limit)
        await self._linked_devices.ensure(device_id, None)
        await self._linked_devices.link(
            device_id,
            telegram_id=telegram_id,
            panel_user_id=profile.id,
            short_uuid=profile.short_uuid,
        )

from contextlib import suppress
from typing import Any

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.exceptions import NotFoundError
from remnapy.models import UpdateUserRequestDto, UserResponseDto

from app.core.db.uow import UnitOfWork
from app.modules.subscriptions import SubscriptionRepository
from app.modules.tobevpn.exceptions import DevicePanelError
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_by_username, panel_call
from app.modules.tobevpn.trial_user import trial_username, with_device_notes


class GuestTransfer:
    """What the device used as a guest goes to its owner, and the guest's panel user goes away.

    Runs after the sign-in is saved: a silent panel costs only this clean-up."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        linked_devices: LinkedDeviceRepository,
        subscriptions: SubscriptionRepository,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._linked_devices = linked_devices
        self._subscriptions = subscriptions
        self._uow = uow

    async def run(self, device_id: str, profile: UserResponseDto, *, is_new_trial: bool) -> None:
        with suppress(DevicePanelError):
            async with panel_call("the guest's user", share=0.4):
                guest = await find_by_username(self._remnawave_sdk, trial_username(device_id))
            if guest is None:
                return
            if guest.id == profile.id:
                await self._describe(profile, device_id)
                return
            async with self._uow:
                owned = await self._subscriptions.find_by_remnawave_user_id(guest.id)
                # an admin has given this panel user to somebody: not a guest any more
                if owned is not None or guest.telegram_id is not None:
                    return
                used = int(guest.user_traffic.lifetime_used_traffic_bytes or 0)
                if used > 0:
                    await self._linked_devices.add_saved_traffic(device_id, used)
            # a failure here must not keep the guest's access alive
            with suppress(DevicePanelError):
                await self._describe(profile, device_id, used if is_new_trial else 0)
            async with panel_call("the guest's removal", share=0.4):
                with suppress(NotFoundError):
                    await self._remnawave_sdk.users.delete_user(guest.id)
            logger.info(f"Guest panel user '{guest.id}' replaced by '{profile.id}'")

    async def _describe(
        self, profile: UserResponseDto, device_id: str, used_by_guest: int = 0
    ) -> None:
        changes: dict[str, Any] = {}
        description = with_device_notes(profile.description, device_id, 0)
        if description != (profile.description or "").strip():
            changes["description"] = description
        limit = int(profile.traffic_limit_bytes or 0)
        if limit > 0 and used_by_guest > 0:
            # 0 would lift the limit
            changes["traffic_limit_bytes"] = max(limit - used_by_guest, 1)
        if changes:
            async with panel_call("the owner's notes", share=0.4):
                await self._remnawave_sdk.users.update_user(
                    UpdateUserRequestDto(id=profile.id, **changes)
                )

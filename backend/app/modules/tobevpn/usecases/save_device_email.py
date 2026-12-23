from contextlib import suppress

from remnapy import RemnawaveSDK
from remnapy.exceptions import NotFoundError
from remnapy.models import UpdateUserRequestDto

from app.modules.tobevpn.dto import SaveDeviceEmailDto
from app.modules.tobevpn.exceptions import (
    DeviceEmailNotSavedError,
    DevicePanelError,
    DeviceProfileMissingError,
    PanelUserMismatchError,
)
from app.modules.tobevpn.panel import find_by_username, find_panel_user, find_profile, panel_call
from app.modules.tobevpn.trial_user import trial_username


class SaveDeviceEmailUseCase:
    """Only a contact on the panel user: the shop's own `users.email` holds proven addresses."""

    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk

    async def execute(self, data: SaveDeviceEmailDto) -> None:
        user_id = await self._find_user_id(data)
        is_saved = False
        try:
            async with panel_call("the saved email", share=0.4):
                # deleted from the panel meanwhile
                with suppress(NotFoundError):
                    await self._remnawave_sdk.users.update_user(
                        UpdateUserRequestDto(id=user_id, email=data.email)
                    )
                    is_saved = True
        except DevicePanelError as error:
            raise DeviceEmailNotSavedError("Failed to save email") from error
        if not is_saved:
            raise DeviceEmailNotSavedError("User not found")

    async def _find_user_id(self, data: SaveDeviceEmailDto) -> int:
        session, sdk, user = data.session, self._remnawave_sdk, None
        async with panel_call("the device's user", share=0.6):
            if session.panel_user_id is not None:
                user = await find_panel_user(sdk, session.panel_user_id)
            if user is None and session.telegram_id is not None:
                user = await find_profile(sdk, session.telegram_id)
            if user is None:
                user = await find_by_username(sdk, trial_username(session.device_id))
        if user is None:
            raise DeviceProfileMissingError
        if data.panel_user_uuid not in (None, session.panel_user_uuid):
            raise PanelUserMismatchError("panel_user_uuid")
        if data.panel_user_id not in (None, user.id):
            raise PanelUserMismatchError("panel_user_id")
        return user.id

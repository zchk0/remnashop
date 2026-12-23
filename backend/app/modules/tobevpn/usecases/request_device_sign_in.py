from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.modules.tobevpn.dto import RequestDeviceSignInDto
from app.modules.tobevpn.exceptions import PanelUserMismatchError, SignInTokenTakenError
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_by_username, panel_call
from app.modules.tobevpn.sign_in_codes import new_sign_in_token
from app.modules.tobevpn.sign_in_repository import DeviceSignInRepository
from app.modules.tobevpn.trial_user import trial_username


class RequestDeviceSignInUseCase:
    """The token the app puts into its link to the bot."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        sign_ins: DeviceSignInRepository,
        linked_devices: LinkedDeviceRepository,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._sign_ins = sign_ins
        self._linked_devices = linked_devices
        self._uow = uow

    async def execute(self, data: RequestDeviceSignInDto) -> str:
        await self._check_panel_user(data)
        token, session = data.token or new_sign_in_token(), data.session
        async with self._uow:
            await self._linked_devices.ensure(session.device_id, None)
            if not await self._sign_ins.open(
                token, device_id=session.device_id, session_id=session.session_id
            ):
                raise SignInTokenTakenError
        return token

    async def _check_panel_user(self, data: RequestDeviceSignInDto) -> None:
        """The app may name the panel user it connects with: the account's or the guest's."""
        session = data.session
        named_id, named_uuid = data.panel_user_id, data.panel_user_uuid
        if named_id is None and named_uuid is None:
            return
        knows_uuid = named_uuid in (None, session.panel_user_uuid)
        if (
            session.telegram_id is not None
            and knows_uuid
            and named_id in (None, session.panel_user_id)
        ):
            return
        async with panel_call("the guest's user"):
            guest = await find_by_username(self._remnawave_sdk, trial_username(session.device_id))
        # the panel has no uuids any more: only the row remembers one
        is_guest = (
            guest is not None
            and named_id in (None, guest.id)
            and (named_uuid is None or (knows_uuid and session.panel_user_id == guest.id))
        )
        if not is_guest:
            raise PanelUserMismatchError("panel_user_id")

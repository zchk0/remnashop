from loguru import logger
from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.device_binder import DeviceBinder
from app.modules.tobevpn.dto import ConfirmTvPairingDto, TvPairingStatus
from app.modules.tobevpn.exceptions import (
    DeviceNotLinkedError,
    DeviceProfileMissingError,
    PairingCodeExpiredError,
    PairingCodeNotFoundError,
    PairingCodeUsedError,
)
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_profile, panel_call
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.sign_in_codes import PAIRING_LIFETIME
from app.modules.tobevpn.sign_in_repository import TvPairingRepository


class ConfirmTvPairingUseCase:
    """A signed-in phone gives its account to the TV showing the code."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        pairings: TvPairingRepository,
        sessions: DeviceSessionRepository,
        linked_devices: LinkedDeviceRepository,
        device_binder: DeviceBinder,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._pairings = pairings
        self._sessions = sessions
        self._linked_devices = linked_devices
        self._device_binder = device_binder
        self._uow = uow

    async def execute(self, data: ConfirmTvPairingDto) -> None:
        telegram_id = data.telegram_id
        async with panel_call("the customer's profile", share=0.6):
            profile = await find_profile(self._remnawave_sdk, telegram_id)
        if profile is None:
            raise DeviceProfileMissingError
        async with self._uow:
            pairing = await self._pairings.find(data.code)
        if pairing is None:
            raise PairingCodeNotFoundError
        if pairing.status is TvPairingStatus.COMPLETED:
            raise PairingCodeUsedError
        if datetime_now() - pairing.created_at > PAIRING_LIFETIME:
            raise PairingCodeExpiredError

        others = await self._device_binder.count_others(profile, pairing.device_id)
        async with self._uow:
            # the row before the account, as the old device service locks them
            if not await self._pairings.complete(data.code, telegram_id):
                raise PairingCodeUsedError
            await self._linked_devices.lock_account(telegram_id)
            confirming = await self._linked_devices.find(data.session.device_id)
            # unlinked while the panel was answering
            if confirming is None or confirming.telegram_id != telegram_id:
                raise DeviceNotLinkedError
            await self._device_binder.bind(pairing.device_id, telegram_id, profile, others)
            # a phone that never proved its Telegram can't prove it for the TV
            if (
                data.session.verified_telegram_id == telegram_id
                and pairing.device_session_id is not None
            ):
                await self._sessions.verify_telegram(
                    pairing.device_id, pairing.device_session_id, telegram_id
                )
        logger.info(f"TV paired in the app by telegram '{telegram_id}'")

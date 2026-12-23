from contextlib import suppress
from typing import Optional

from remnapy import RemnawaveSDK

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import TvPairingStateDto, TvPairingStatus
from app.modules.tobevpn.exceptions import DevicePanelError
from app.modules.tobevpn.panel import find_profile, panel_call
from app.modules.tobevpn.sign_in_codes import PAIRING_LIFETIME
from app.modules.tobevpn.sign_in_repository import TvPairingRepository


class GetTvPairingUseCase:
    """No session: the code itself is the secret of the TV that shows it."""

    def __init__(
        self, remnawave_sdk: RemnawaveSDK, pairings: TvPairingRepository, uow: UnitOfWork
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._pairings = pairings
        self._uow = uow

    async def execute(self, code: str) -> Optional[TvPairingStateDto]:
        async with self._uow:
            pairing = await self._pairings.find(code)
        if pairing is None:
            return None
        if pairing.status is TvPairingStatus.PENDING:
            is_expired = datetime_now() - pairing.created_at > PAIRING_LIFETIME
            return TvPairingStateDto(
                status=TvPairingStatus.EXPIRED if is_expired else TvPairingStatus.PENDING
            )
        profile = None
        if pairing.telegram_id is not None:
            # the TV is paired either way, and asks for its panel user again later
            with suppress(DevicePanelError):
                async with panel_call("the paired TV's user"):
                    profile = await find_profile(self._remnawave_sdk, pairing.telegram_id)
        return TvPairingStateDto(
            status=TvPairingStatus.COMPLETED,
            telegram_id=pairing.telegram_id,
            short_uuid=profile.short_uuid if profile is not None else None,
            panel_user_id=profile.id if profile is not None else None,
        )

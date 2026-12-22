from typing import Optional

from app.core.constants import REFERRAL_START_PREFIX, T_ME
from app.core.db.uow import UnitOfWork
from app.modules.settings import SettingsRepository, bot_username
from app.modules.tobevpn.dto import DeviceReferralsDto, ListDeviceReferralsDto
from app.modules.tobevpn.exceptions import DeviceTelegramError
from app.modules.tobevpn.repository import DeviceReferralRepository
from app.modules.users import UserRepository


class ListDeviceReferralsUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(
        self,
        referrals: DeviceReferralRepository,
        users: UserRepository,
        settings: SettingsRepository,
        uow: UnitOfWork,
    ) -> None:
        self._referrals = referrals
        self._users = users
        self._settings = settings
        self._uow = uow

    async def execute(self, data: ListDeviceReferralsDto) -> Optional[DeviceReferralsDto]:
        async with self._uow:
            user = await self._users.find_by_telegram_id(data.telegram_id)
            if user is None or user.deleted_at is not None or user.referral_code is None:
                return None
            referrer = await self._referrals.find_referrer(user.id)
            items, total = await self._referrals.list_invited(
                user.id, limit=data.limit, offset=data.offset
            )
            settings = await self._settings.get_bot_settings()
        # may ask Telegram, so the transaction is closed by now
        username = await bot_username(settings)
        if username is None:
            raise DeviceTelegramError("The bot username is unknown")
        return DeviceReferralsDto(
            referral_code=user.referral_code,
            referral_url=f"{T_ME}{username}?start={REFERRAL_START_PREFIX}{user.referral_code}",
            referrer=referrer,
            items=items,
            total=total,
        )

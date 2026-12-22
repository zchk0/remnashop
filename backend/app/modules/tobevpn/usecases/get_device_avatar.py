from typing import Optional

from loguru import logger

from app.core.db.uow import UnitOfWork
from app.core.telegram_api import BOT_API_ERRORS, bot_api_error_text, bot_client
from app.modules.settings import SettingsRepository
from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from app.modules.tobevpn.exceptions import DeviceTelegramError


class GetDeviceAvatarUseCase:
    """The owner comes from the device's own binding, never from the request."""

    def __init__(
        self, settings: SettingsRepository, cache: DeviceAvatarCache, uow: UnitOfWork
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._uow = uow

    async def execute(self, telegram_id: int) -> Optional[bytes]:
        cached = await self._cache.get(telegram_id)
        if cached is not None:
            return cached
        async with self._uow:
            settings = await self._settings.get_bot_settings()
        if settings.token is None:
            raise DeviceTelegramError("The bot isn't configured")
        try:
            async with bot_client(settings.token.get_secret_value(), settings.proxy) as bot:
                found = await bot.call("getUserProfilePhotos", user_id=telegram_id, limit=1)
                if not found["photos"]:
                    return None
                # sizes go from the smallest to the original
                photo = await bot.download(found["photos"][0][-1]["file_id"])
        except BOT_API_ERRORS as error:
            logger.warning(f"Failed to fetch a device avatar: {bot_api_error_text(error)}")
            raise DeviceTelegramError("Telegram refused the photo") from error
        await self._cache.put(telegram_id, photo)
        return photo

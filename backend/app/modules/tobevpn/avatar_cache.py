from base64 import b64decode, b64encode
from typing import Final, Optional

from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.constants import REDIS_KEY_PREFIX, TTL_5M

_KEY_PREFIX: Final[str] = f"{REDIS_KEY_PREFIX}device-avatar:"


class DeviceAvatarCache:
    """Shared by every api process. The client decodes replies to text, hence base64."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def get(self, telegram_id: int) -> Optional[bytes]:
        try:
            cached = await self._redis.get(f"{_KEY_PREFIX}{telegram_id}")
        except RedisError as error:
            logger.warning(f"Device avatar cache read failed: {error}")
            return None
        return b64decode(cached) if cached else None

    async def put(self, telegram_id: int, photo: bytes) -> None:
        try:
            await self._redis.set(
                f"{_KEY_PREFIX}{telegram_id}", b64encode(photo).decode(), ex=TTL_5M
            )
        except RedisError as error:
            logger.warning(f"Device avatar cache write failed: {error}")

import time
from collections.abc import Awaitable, Callable
from uuid import uuid4

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)
from aiogram.types import Message
from loguru import logger
from pydantic import BaseModel, Field, ValidationError
from redis.asyncio import Redis

from src.application.dto import MediaDescriptorDto
from src.core.constants import TTL_1D
from src.core.enums import MediaType, MessageEffectId
from src.core.types import AnyKeyboard

_QUEUE = "remnashop:admin_telegram:queue"
_HOLD = "remnashop:admin_telegram:hold"
_MAX_CARDS = 500
_EXTEND_HOLD = """
if redis.call("ttl", KEYS[1]) < tonumber(ARGV[1]) then
    redis.call("set", KEYS[1], "1", "EX", ARGV[1])
end
"""


class AdminCard(BaseModel):
    # Unique even for two identical cards when a concurrent push trims the list.
    id: str = Field(default_factory=lambda: uuid4().hex)
    chat_id: int
    thread_id: int | None = None
    text: str
    markup: AnyKeyboard | None = None
    media: MediaDescriptorDto | None = None
    media_type: MediaType | None = None
    silent: bool = False
    effect: MessageEffectId | None = None
    preview_disabled: bool = True
    preview_url: str | None = None
    delete_after: int | None = None


class AdminTelegramQueue:
    def __init__(
        self, redis: Redis, send: Callable[[AdminCard], Awaitable[Message | None]]
    ) -> None:
        self.redis = redis
        self.send = send

    async def _hold(self, seconds: int) -> None:
        await self.redis.eval(_EXTEND_HOLD, 1, _HOLD, max(1, seconds))  # type: ignore[misc]

    async def deliver(self, card: AdminCard) -> Message | None:
        if not await self.redis.exists(_HOLD, _QUEUE):
            try:
                return await self.send(card)
            except TelegramRetryAfter as e:
                await self._hold(e.retry_after)
        async with self.redis.pipeline() as pipe:
            pipe.rpush(_QUEUE, card.model_dump_json(exclude_defaults=True))
            pipe.ltrim(_QUEUE, -_MAX_CARDS, -1)
            pipe.expire(_QUEUE, TTL_1D)
            await pipe.execute()
        return None

    async def drain(self) -> None:
        if not await self.redis.set(_QUEUE + ":drain", "1", ex=55, nx=True):
            return
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not await self.redis.exists(_HOLD):
            raw = await self.redis.lindex(_QUEUE, 0)  # type: ignore[misc]
            if raw is None:
                break
            try:
                await self.send(AdminCard.model_validate_json(raw))
            except TelegramRetryAfter as e:
                await self._hold(e.retry_after)
                break
            except (
                ValidationError,
                TelegramBadRequest,
                TelegramForbiddenError,
                TelegramNotFound,
                FileNotFoundError,
            ) as e:
                logger.warning("Cannot deliver queued admin notification ({})", type(e).__name__)
            # A network failure leaves this item at the head for the next run.
            await self.redis.lrem(_QUEUE, 1, raw)  # type: ignore[misc]

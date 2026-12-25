import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Final, Optional

from loguru import logger
from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis

from app.core.constants import REDIS_KEY_PREFIX, TTL_1D
from app.core.telegram_api import (
    BOT_API_ERRORS,
    BotApiRefusedError,
    bot_api_error_text,
    bot_client,
)
from app.modules.notifications.telegram import TELEGRAM_TIMEOUT_SECONDS

_HOLD: Final[str] = f"{REDIS_KEY_PREFIX}notification_telegram_hold"
_QUEUE: Final[str] = f"{REDIS_KEY_PREFIX}notification_telegram_queue"
# a flood lasting hours keeps the newest cards; older ones are what the bell still shows
# a group allows the bot 20 messages a minute: its flood wait mustn't hold the admins' own cards
_SHARED_SUFFIX: Final[str] = "_shared"
_MAX_QUEUED: Final[int] = 500
_QUEUE_TTL_S: Final[int] = TTL_1D
# one drain fits well inside the flush task's 55 s lock; the rest waits for the next run,
# and Telegram's own flood wait stops it sooner
_DRAIN_BUDGET_S: Final[float] = 30.0
# pops the head only if it is still the card just sent: a trim by a concurrent push,
# or another drain, may have moved it
_POP_IF_HEAD: Final[str] = """
if redis.call('LINDEX', KEYS[1], 0) == ARGV[1] then
  return redis.call('LPOP', KEYS[1])
end
return false
"""


@dataclass(frozen=True, kw_only=True)
class _QueuedCard:
    chat_id: int
    text: str
    reply_markup: Optional[dict[str, Any]] = None
    topic_id: Optional[int] = None


@dataclass(frozen=True, kw_only=True)
class _Sent:
    delivered: bool
    # Telegram's flood wait, when it refused for one
    retry_after: Optional[float] = None


_CARD_ADAPTER: Final[TypeAdapter[_QueuedCard]] = TypeAdapter(_QueuedCard)


async def _send(token: str, proxy: Optional[str], card: _QueuedCard) -> _Sent:
    try:
        async with bot_client(token, proxy, timeout=TELEGRAM_TIMEOUT_SECONDS) as bot:
            await bot.call(
                "sendMessage",
                chat_id=card.chat_id,
                message_thread_id=card.topic_id,
                text=card.text,
                reply_markup=card.reply_markup,
                parse_mode="HTML",
            )
    except BotApiRefusedError as error:
        if error.retry_after is not None:
            logger.warning(
                f"Telegram flood control: admin notifications held for {error.retry_after:.0f}s"
            )
            return _Sent(delivered=False, retry_after=error.retry_after)
        level = "INFO" if error.error_code == HTTPStatus.FORBIDDEN else "WARNING"
        logger.log(level, f"Telegram notification to {card.chat_id} refused: {error.description}")
        return _Sent(delivered=False)
    except BOT_API_ERRORS as error:
        logger.warning(
            f"Telegram notification to {card.chat_id} failed: {bot_api_error_text(error)}"
        )
        return _Sent(delivered=False)
    return _Sent(delivered=True)


class AdminTelegramQueue:
    """Admin cards Telegram refused under flood control wait here, in order, until it
    lets the bot send again; `drain` runs from the notifications flush task."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def send(
        self,
        token: str,
        proxy: Optional[str],
        chat_id: int,
        text: str,
        reply_markup: Optional[dict[str, Any]] = None,
        *,
        topic_id: Optional[int] = None,
        shared: bool = False,
    ) -> bool:
        """Whether the card was sent or queued; `shared` is a team chat's card."""
        card = _QueuedCard(chat_id=chat_id, text=text, reply_markup=reply_markup, topic_id=topic_id)
        lane = _SHARED_SUFFIX if shared else ""
        # behind a flood wait or earlier cards: a direct send would jump the line
        if await self._redis.exists(_HOLD + lane) or await self._redis.llen(_QUEUE + lane):  # type: ignore[misc]
            await self._push(card, lane)
            return True
        sent = await _send(token, proxy, card)
        if sent.retry_after is not None:
            await self._hold(sent.retry_after, lane)
            await self._push(card, lane)
            return True
        return sent.delivered

    async def drain(self, token: str, proxy: Optional[str]) -> int:
        """Returns how many cards left the queue, sent or refused for good."""
        deadline = time.monotonic() + _DRAIN_BUDGET_S
        return await self._drain_lane(token, proxy, "", deadline) + await self._drain_lane(
            token, proxy, _SHARED_SUFFIX, deadline
        )

    async def _drain_lane(
        self, token: str, proxy: Optional[str], lane: str, deadline: float
    ) -> int:
        done = 0
        while time.monotonic() < deadline and not await self._redis.exists(_HOLD + lane):
            raw = await self._redis.lindex(_QUEUE + lane, 0)  # type: ignore[misc]
            if raw is None:
                break
            try:
                card = _CARD_ADAPTER.validate_json(raw)
            except ValidationError:
                logger.warning("Unreadable admin Telegram card dropped from the queue")
                await self._pop_if_head(raw, lane)
                continue
            sent = await _send(token, proxy, card)
            if sent.retry_after is not None:
                await self._hold(sent.retry_after, lane)
                break
            # peeked, not popped: a card refused for flood stays first in line
            await self._pop_if_head(raw, lane)
            done += 1
        return done

    async def _pop_if_head(self, raw: str, lane: str) -> None:
        await self._redis.eval(_POP_IF_HEAD, 1, _QUEUE + lane, raw)  # type: ignore[misc]

    async def _hold(self, retry_after: float, lane: str) -> None:
        await self._redis.set(_HOLD + lane, "1", px=max(1, int(retry_after * 1000)))

    async def _push(self, card: _QueuedCard, lane: str) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.rpush(_QUEUE + lane, _CARD_ADAPTER.dump_json(card))
            pipe.ltrim(_QUEUE + lane, -_MAX_QUEUED, -1)
            pipe.expire(_QUEUE + lane, _QUEUE_TTL_S)
            await pipe.execute()

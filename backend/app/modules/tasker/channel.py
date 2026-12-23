from typing import Any, Final, Optional, Union
from urllib.parse import urlsplit

from loguru import logger

from app.core.error_codes import ErrorCode
from app.core.exceptions import ValidationError
from app.core.telegram_api import BOT_API_ERRORS, BotApiRefusedError, bot_api_error_text, bot_client
from app.modules.settings import BotSettingsDto
from app.modules.tasker.dto import CHANNEL_URL_PREFIX, TaskChannelDto

_TIMEOUT_S: Final[float] = 5.0
_CHECK_ERRORS: Final[tuple[type[Exception], ...]] = (*BOT_API_ERRORS, ValidationError)
_MEMBER_STATUSES: Final[frozenset[str]] = frozenset({"member", "administrator", "creator"})
_ADMIN_STATUSES: Final[frozenset[str]] = frozenset({"administrator", "creator"})


def _no_access() -> ValidationError:
    return ValidationError(
        "The bot is not an admin of this channel", code=ErrorCode.CHANNEL_NOT_ACCESSIBLE
    )


async def _call(settings: BotSettingsDto, method: str, **params: Any) -> dict[str, Any]:
    if settings.token is None:
        raise _no_access()
    async with bot_client(
        settings.token.get_secret_value(), settings.proxy, timeout=_TIMEOUT_S
    ) as bot:
        reply: dict[str, Any] = await bot.call(method, **params)
        return reply


async def is_task_channel_member(
    settings: BotSettingsDto, channel_id: int, telegram_id: int
) -> Optional[bool]:
    """None when Telegram didn't say: a reward needs a proven membership, unlike a gate."""
    try:
        member = await _call(settings, "getChatMember", chat_id=channel_id, user_id=telegram_id)
    except _CHECK_ERRORS as error:
        logger.warning(
            f"Membership check in task channel '{channel_id}' failed: {bot_api_error_text(error)}"
        )
        return None
    return member.get("status") in _MEMBER_STATUSES


async def assert_bot_admin(settings: BotSettingsDto, channel_id: int) -> None:
    try:
        member = await _call(
            settings, "getChatMember", chat_id=channel_id, user_id=_bot_id(settings)
        )
    except BOT_API_ERRORS as error:
        raise _no_access() from error
    if member.get("status") not in _ADMIN_STATUSES:
        raise _no_access()


async def lookup_channel(settings: BotSettingsDto, reference: str) -> TaskChannelDto:
    try:
        chat = await _call(settings, "getChat", chat_id=_chat_id(reference))
    except BotApiRefusedError as error:
        raise _no_access() from error
    except BOT_API_ERRORS as error:
        raise ValidationError(
            "Telegram didn't answer", code=ErrorCode.CHANNEL_TASK_TELEGRAM_UNAVAILABLE
        ) from error
    if chat.get("type") != "channel":
        raise _invalid("Only a channel can be a task")
    await assert_bot_admin(settings, chat["id"])
    username = chat.get("username")
    return TaskChannelDto(
        channel_id=chat["id"],
        title=str(chat.get("title") or ""),
        channel_url=f"{CHANNEL_URL_PREFIX}{username}" if username else None,
    )


def _invalid(message: str) -> ValidationError:
    return ValidationError(message, code=ErrorCode.CHANNEL_TASK_CHANNEL_INVALID)


def _bot_id(settings: BotSettingsDto) -> int:
    if settings.token is None:
        raise _no_access()
    return int(settings.token.get_secret_value().partition(":")[0])


def _chat_id(reference: str) -> Union[int, str]:
    value = reference.strip()
    if value.removeprefix("-").isdecimal():
        return int(value)
    if value.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        value = urlsplit(value if "://" in value else f"https://{value}").path.strip("/")
        if "/" in value or value.startswith("+"):
            # an invite or a post link names no channel the bot could look up
            raise _invalid("Send the channel's id: Telegram can't find it by this link")
    return "@" + value.removeprefix("@")

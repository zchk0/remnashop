import re
from http import HTTPStatus
from typing import Any, Final, Optional, Union

from app.core.error_codes import ErrorCode
from app.core.exceptions import ValidationError
from app.core.telegram_api import BOT_API_ERRORS, BotApi, BotApiRefusedError, bot_client
from app.modules.notifications.dto import TelegramChatDto

_TIMEOUT_S: Final[float] = 5.0
_LINK: Final[re.Pattern[str]] = re.compile(r"^(?:https?://)?t\.me/(.+)$", re.IGNORECASE)
_USERNAME: Final[re.Pattern[str]] = re.compile(r"^@?([A-Za-z]\w{3,31})$")
# a private chat's link holds its id without this prefix
_PRIVATE_LINK: Final[re.Pattern[str]] = re.compile(r"^c/(\d+)$")
_SUPERGROUP_PREFIX: Final[str] = "-100"
_POSTING_STATUSES: Final[frozenset[str]] = frozenset({"member", "administrator", "creator"})
# "General": Telegram refuses a message addressed to it by id
_GENERAL_TOPIC_ID: Final[int] = 1


def _invalid() -> ValidationError:
    return ValidationError(
        "Not a Telegram group or channel", code=ErrorCode.NOTIFICATION_CHAT_INVALID
    )


def _topic_invalid() -> ValidationError:
    return ValidationError(
        "The chat has no such topic", code=ErrorCode.NOTIFICATION_CHAT_TOPIC_INVALID
    )


def no_access() -> ValidationError:
    return ValidationError(
        "The bot can't post to this chat", code=ErrorCode.NOTIFICATION_CHAT_NOT_ACCESSIBLE
    )


def parse_chat_reference(reference: str) -> tuple[Union[int, str], Optional[int]]:
    """The chat as the Bot API takes it, and the number a link has after the chat:
    a topic's id in a forum, a message's anywhere else."""
    value = reference.strip()
    if re.fullmatch(r"-?\d{1,18}", value, re.ASCII):
        return int(value), None
    number: Optional[int] = None
    link = _LINK.match(value)
    if link is not None:
        parts = link[1].partition("?")[0].strip("/").split("/")
        size = 2 if parts[0] == "c" else 1
        if len(parts) > size and re.fullmatch(r"\d{1,9}", parts[size], re.ASCII):
            number = int(parts[size])
        value = "/".join(parts[:size])
        private = _PRIVATE_LINK.match(value)
        if private is not None:
            return int(f"{_SUPERGROUP_PREFIX}{private[1]}"), number
    username = _USERNAME.match(value)
    if username is None:
        # an invite link names no chat the bot could look up
        raise _invalid()
    return f"@{username[1]}", number


async def _assert_can_post(bot: BotApi, chat: dict[str, Any]) -> None:
    member = await bot.call("getChatMember", chat_id=chat["id"], user_id=bot.id)
    status = member.get("status")
    if chat.get("type") == "channel":
        allowed = status == "administrator" and member.get("can_post_messages") is True
    else:
        allowed = status in _POSTING_STATUSES or (
            status == "restricted" and member.get("can_send_messages") is True
        )
    if not allowed:
        raise no_access()


async def lookup_chat(
    token: str, proxy: Optional[str], reference: str, topic_id: Optional[int]
) -> TelegramChatDto:
    chat_ref, number = parse_chat_reference(reference)
    try:
        async with bot_client(token, proxy, timeout=_TIMEOUT_S) as bot:
            chat = await bot.call("getChat", chat_id=chat_ref)
            if chat.get("type") not in ("group", "supergroup", "channel"):
                raise _invalid()
            await _assert_can_post(bot, chat)
    except BOT_API_ERRORS as error:
        raise chat_error(error) from error
    is_forum = chat.get("is_forum") is True
    if topic_id is not None and not is_forum:
        raise _topic_invalid()
    if topic_id is None and is_forum:
        topic_id = number
    return TelegramChatDto(
        chat_id=chat["id"],
        title=str(chat.get("title") or chat["id"]),
        topic_id=None if topic_id == _GENERAL_TOPIC_ID else topic_id,
    )


def chat_error(error: BaseException) -> ValidationError:
    if not isinstance(error, BotApiRefusedError) or error.error_code not in (
        HTTPStatus.BAD_REQUEST,
        HTTPStatus.FORBIDDEN,
    ):
        return ValidationError(
            "Telegram didn't take the request",
            code=ErrorCode.NOTIFICATION_CHAT_TELEGRAM_UNAVAILABLE,
        )
    description = error.description.lower()
    if "thread not found" in description or "topic" in description:
        return _topic_invalid()
    return no_access()

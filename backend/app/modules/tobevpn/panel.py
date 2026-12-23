import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Final, Optional

from loguru import logger
from pydantic import ValidationError
from remnapy import RemnawaveSDK
from remnapy.exceptions import NotFoundError
from remnapy.models import UserResponseDto

from app.modules.subscriptions import panel_users_where
from app.modules.tobevpn.exceptions import DevicePanelError

# the apps hang up after 8 seconds, the shared client may retry for much longer
_PANEL_TIMEOUT_S: Final[float] = 7.0


@asynccontextmanager
async def panel_call(what: str, *, share: float = 1) -> AsyncIterator[None]:
    """Any failure of the panel, silence included, as one error. Outside a transaction.

    `share` is the part of the time a request with several calls may spend here."""
    try:
        async with asyncio.timeout(_PANEL_TIMEOUT_S * share):
            yield
    except Exception as error:
        # a validation error quotes the panel's answer, credentials included
        reason = type(error).__name__ if isinstance(error, ValidationError) else repr(error)
        logger.warning("Panel gave the apps no {}: {}", what, reason)
        raise DevicePanelError(what) from error


async def find_profile(sdk: RemnawaveSDK, telegram_id: int) -> Optional[UserResponseDto]:
    """The account's first panel user, the one the apps connect with."""
    profiles = await panel_users_where(sdk, telegram_id=telegram_id)
    return profiles[0] if profiles else None


async def find_panel_user(sdk: RemnawaveSDK, panel_user_id: int) -> Optional[UserResponseDto]:
    with suppress(NotFoundError):
        return await sdk.users.get_user_by_id(panel_user_id)
    return None


async def find_by_username(sdk: RemnawaveSDK, username: str) -> Optional[UserResponseDto]:
    with suppress(NotFoundError):
        return await sdk.users.get_user_by_username(username)
    return None


async def find_by_short_uuid(sdk: RemnawaveSDK, short_uuid: str) -> Optional[UserResponseDto]:
    with suppress(NotFoundError):
        return await sdk.users.get_user_by_short_uuid(short_uuid)
    return None

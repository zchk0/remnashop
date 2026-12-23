import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

from loguru import logger
from pydantic import ValidationError

from app.modules.tobevpn.exceptions import DevicePanelError

# the apps hang up after 8 seconds, the shared client may retry for much longer
_PANEL_TIMEOUT_S: Final[float] = 7.0


@asynccontextmanager
async def panel_read(what: str) -> AsyncIterator[None]:
    """Any failure of the panel, silence included, as one error. Outside a transaction."""
    try:
        async with asyncio.timeout(_PANEL_TIMEOUT_S):
            yield
    except Exception as error:
        # a validation error quotes the panel's answer, credentials included
        reason = type(error).__name__ if isinstance(error, ValidationError) else repr(error)
        logger.warning("Panel gave the apps no {}: {}", what, reason)
        raise DevicePanelError(what) from error

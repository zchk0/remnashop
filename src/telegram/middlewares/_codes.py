from typing import Optional

from aiogram.types import Message, TelegramObject
from dishka import AsyncContainer
from loguru import logger
from redis.asyncio import Redis

from src.application.common.dao import AdLinkDao
from src.core.enums import Deeplink


def _parse_deeplink_code(event: TelegramObject, deeplink: Deeplink) -> Optional[str]:
    if not isinstance(event, Message) or not event.text:
        return None

    parts = event.text.split()
    if len(parts) <= 1:
        return None

    code = parts[1]
    prefix = deeplink.with_underscore
    if code.startswith(prefix):
        raw = code[len(prefix) :]
        logger.debug(f"Parsed '{deeplink.value}' code '{raw}' from deeplink")
        return raw

    return None


def parse_referral_code(event: TelegramObject) -> Optional[str]:
    return _parse_deeplink_code(event, Deeplink.REFERRAL)


def parse_ad_link_code(event: TelegramObject) -> Optional[str]:
    return _parse_deeplink_code(event, Deeplink.ADVERTISING)


async def remember_ad_offer(event: TelegramObject, user_id: int, container: AsyncContainer) -> None:
    """Preserve the exact offer while /start is interrupted by rules or a channel check."""
    code = parse_ad_link_code(event)
    if not code:
        return
    try:
        links = await container.get(AdLinkDao)
        link = await links.get_by_code(code)
        redis = await container.get(Redis)
        key = f"pending_ad_offer:{user_id}"
        if link and link.is_active and link.allow_bot and link.promocode_id:
            await redis.set(key, f"{link.promocode_id}:{code}", ex=900)
        else:
            await redis.delete(key)
    except Exception:
        logger.exception("Could not save an advertising offer during onboarding")

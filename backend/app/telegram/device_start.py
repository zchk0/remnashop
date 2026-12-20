"""Only the private chat's authenticated sender may bind a device."""

import os
import re

import httpx
from aiogram.types import Message

from app.modules.users import UserDto


async def device_start(message: Message, user: UserDto) -> bool:
    if (
        message.chat.type != "private"
        or not message.from_user
        or message.from_user.is_bot
        or message.from_user.id != user.telegram_id
        or user.is_blocked
    ):
        return False
    parts = (message.text or "").split()
    if len(parts) != 2 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", parts[1]):
        return False
    if parts[1].startswith(("webauth", "ad", "ref", "promo", "buy_", "plan", "invite")):
        return False
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(
                "http://tobevpn:8010/internal/device-start",
                headers={"Authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]},
                json={"telegram_id": message.from_user.id, "token": parts[1]},
            )
            response.raise_for_status()
            text = response.json().get("text")
    except (httpx.HTTPError, ValueError):
        return False
    if not text:
        return False
    await message.answer(text)
    return True

"""Verify that the device bridge leaves native Telegram deep links to their routers."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram import Router
from app.telegram.device_start import device_start
from app.telegram.routers import setup_routers
from app.telegram.routers.cabinet_auth.handlers import router as auth_router
from app.telegram.routers.menu.handlers import router as menu_router


async def main():
    root = Router()
    setup_routers(root)
    assert root.sub_routers.index(auth_router) < root.sub_routers.index(menu_router)
    user = SimpleNamespace(telegram_id=101, is_blocked=False)
    message = SimpleNamespace(
        chat=SimpleNamespace(type="private"),
        from_user=SimpleNamespace(id=user.telegram_id, is_bot=False),
        answer=AsyncMock(),
        text=None,
    )
    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as forward:
        for payload in ("webauth_example", "ad_example", "ref_example", "promo_example"):
            message.text = "/start " + payload
            assert not await device_start(message, user)
        forward.assert_not_awaited()
        forward.return_value = httpx.Response(
            200, json={"text": "OK"}, request=httpx.Request("POST", "http://tobevpn:8010")
        )
        message.text = "/start Abc_example_token"
        assert await device_start(message, user)
        assert forward.await_args.kwargs["json"] == {
            "telegram_id": user.telegram_id,
            "token": "Abc_example_token",
        }
        message.answer.assert_awaited_once_with("OK")
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

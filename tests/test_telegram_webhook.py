from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aiogram import Bot, Dispatcher
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError

from src.core.config import AppConfig
from src.core.enums import Locale, PaymentGatewayType
from src.infrastructure.di.providers.bot import _normalize_proxy_url
from src.infrastructure.services.webhook import WebhookService
from src.telegram.routers.extra import inline
from src.web.endpoints.telegram import TelegramWebhookEndpoint


@pytest.fixture
def domains(monkeypatch):
    monkeypatch.setenv("APP_DOMAIN", "shop.example.org")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_DOMAIN", raising=False)
    monkeypatch.delenv("BOT_WEBHOOK_DOMAIN", raising=False)
    monkeypatch.setenv("BOT_USE_BANNERS", "true")
    monkeypatch.setenv("BOT_PROXY_URL", "socks5h://localhost:9000")
    monkeypatch.setenv("BOT_RESET_WEBHOOK", "false")
    monkeypatch.setattr(inline, "get_banner", lambda **kwargs: (Path("menu.jpg"), None))
    return monkeypatch


@pytest.mark.parametrize(
    ("legacy", "new", "host"),
    [
        ("", "", "shop.example.org"),
        ("legacy.example.org:8443", " ", "legacy.example.org:8443"),
        ("", " relay.example.org ", "relay.example.org"),
        ("legacy.example.org", "relay.example.org:443", "relay.example.org:443"),
    ],
)
async def test_webhook_settings_preserve_existing_routes(domains, legacy, new, host):
    domains.setenv("TELEGRAM_WEBHOOK_DOMAIN", legacy)
    domains.setenv("BOT_WEBHOOK_DOMAIN", new)
    cfg = AppConfig.get()
    bot = AsyncMock(id=42, return_value=True)
    dao = AsyncMock()
    dao.is_hash_exists.return_value = False
    crypto = Mock()
    crypto.get_hash.return_value = "expected"
    service = WebhookService(dao, bot, cfg, crypto)
    await service.setup_webhook(["message", "callback_query"])
    request = bot.await_args.args[0]
    assert request.url == f"https://{host}/api/v1/telegram"
    assert request.secret_token == cfg.bot.secret_token.get_secret_value()
    assert request.allowed_updates == ["message", "callback_query"]
    assert crypto.get_hash.call_args.args[0]["url"] == request.url
    dao.save_hash.assert_awaited_once_with(42, "expected")
    assert host not in cfg.bot.safe_webhook_url(cfg.bot_webhook_domain)
    assert _normalize_proxy_url(cfg.bot.proxy_url.get_secret_value()) == "socks5://localhost:9000"
    assert (
        cfg.get_webhook(PaymentGatewayType.PLATEGA)
        == "https://shop.example.org/api/v1/payments/platega"
    )
    assert inline.get_public_banner_url(cfg, Locale.RU).startswith(
        f"https://{legacy or 'shop.example.org'}/api/v1/"
    )
    dao.is_hash_exists.return_value = True
    await service.setup_webhook(["message", "callback_query"])
    assert bot.await_count == 1


@pytest.mark.parametrize("key", ["BOT_WEBHOOK_DOMAIN", "TELEGRAM_WEBHOOK_DOMAIN"])
@pytest.mark.parametrize(
    "value",
    [
        "https://relay.example.org",
        "relay.example.org/path",
        "relay.example.org:5000",
        "change_me",
        "relay.example.org?x=1",
    ],
)
def test_invalid_telegram_host_rejected(domains, key, value):
    domains.setenv(key, value)
    with pytest.raises(ValidationError):
        AppConfig.get()


async def test_relay_preserves_body_and_telegram_header(domains):
    domains.setenv("BOT_WEBHOOK_DOMAIN", "relay.example.org")
    cfg = AppConfig.get()
    app = FastAPI()
    bot = Mock(spec=Bot)
    dispatcher = Mock(spec=Dispatcher)
    dispatcher.feed_update = AsyncMock(return_value=None)
    secret = SecretStr("relay-test")
    endpoint = TelegramWebhookEndpoint(dispatcher, secret.get_secret_value())
    endpoint.register(app, cfg.bot.webhook_path)

    @app.middleware("http")
    async def inject(request, call_next):
        request.state.dishka_container = AsyncMock()
        request.state.dishka_container.get.return_value = bot
        return await call_next(request)

    url = cfg.bot.webhook_url(cfg.domain).get_secret_value()
    header = "X-Telegram-Bot-Api-Secret-Token"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        for headers in [{}, {header: "wrong"}, {"X-Forwarded-Host": "relay.example.org"}]:
            response = await client.post(url, headers=headers, json={"update_id": 42})
            assert response.status_code == 401
        dispatcher.feed_update.assert_not_awaited()
        response = await client.post(
            url,
            headers={header: "relay-test", "X-Forwarded-Proto": "https"},
            json={"update_id": 42},
        )
        assert response.status_code == 200
        assert (await client.post(url + "/invalid", json={"update_id": 42})).status_code == 404
    dispatcher.feed_update.assert_awaited_once()
    assert dispatcher.feed_update.await_args.args[1].update_id == 42

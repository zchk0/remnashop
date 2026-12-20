"""Run in the Telegram image against the disconnected rehearsal database only."""

import asyncio
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram import Router
from app.core.config import AppConfig
from app.core.constants import USER_KEY
from app.core.db.standalone import standalone_session
from app.core.enums import Locale
from app.modules.dialogs import catalog
from app.modules.notifications.render import NotificationRenderer
from app.modules.settings.bot_commands import BOT_COMMANDS
from app.modules.settings.command_translations import build_command_menu
from app.modules.settings.dto import BotCommandDto
from app.modules.subscriptions.repository import SubscriptionRepository
from app.modules.translations import TranslationRepository
from app.modules.translations.seed import ensure_translations_seeded
from app.modules.users.dto import RegisterTelegramUserDto
from app.modules.users.repository import UserRepository
from app.modules.users.usecases.register_telegram_user import RegisterTelegramUserUseCase
from app.telegram.fork_ui import MenuKeyboard, ui
from app.telegram.i18n import read_translator_hub
from app.telegram.routers import setup_routers
from app.telegram.routers.menu.getters import menu_getter
from sqlalchemy import text


async def check_texts(session, config):
    repo = TranslationRepository(session)
    await ensure_translations_seeded(config, repo)
    await session.commit()
    locales = await repo.list_active_locales()
    translations = await repo.get_fluent_text_by_locale(locales)
    assert set(locales) == {Locale.EN, Locale.RU}
    commands = build_command_menu(
        [BotCommandDto(command=c.command, sort_order=i) for i, c in enumerate(BOT_COMMANDS)],
        locales,
        translations,
        await repo.get_default_locale(),
    )
    for lang in ("ru", "en", None):
        assert [x["command"] for x in commands[lang]] == [
            "start",
            "tasks",
            "language",
            "paysupport",
            "rules",
            "help",
            "terms",
        ]
        assert all(x["description"].strip() for x in commands[lang])
    assert commands["ru"][2]["description"] != commands["en"][2]["description"]
    renderer = NotificationRenderer(translations, Locale.RU)
    for locale in locales:
        for trial in ("yes", "no"):
            for event in (
                "Expired",
                "ExpiryDisableWarning",
                "TrafficLimited",
                "Expiring",
                "GraceStarted",
            ):
                title, body = renderer.render(
                    locale,
                    "CustomerSubscription" + event + "Event",
                    dict(  # noqa: C408
                        is_trial=trial,
                        disable_date="31.12.2026",
                        span=2,
                        span_unit="day",
                        traffic_strategy="RESET",
                        reset_at="02.01.2027",
                        grace_until="01.01.2027",
                        traffic_unit="gb",
                        traffic_value=1,
                    ),
                )
                assert title and body and "$" not in body
                if event == "ExpiryDisableWarning":
                    assert "31.12.2026" in body


async def native_menu(session, user, profile):
    config = AppConfig.get()
    repo = SubscriptionRepository(session)
    active = await repo.get_active_by_user(user.id)
    owned = await repo.get_live_by_user(user.id)
    window = catalog.get_window("menu.main")
    buttons = [
        SimpleNamespace(**asdict(b), id=i, is_hidden=False) for i, b in enumerate(window.buttons, 1)
    ]
    cache = SimpleNamespace(
        get_window=AsyncMock(return_value=SimpleNamespace(banner_name="default", buttons=buttons))
    )
    shop = SimpleNamespace(
        max_active_subscriptions=1, support_telegram="test_support", support_url=None
    )
    trial = SimpleNamespace(is_trial_available=False, plan=None)
    # Use the actual 1.2.1 getter with the pinned catalog and disconnected settings.
    data = await menu_getter.__dishka_orig_func__(
        SimpleNamespace(middleware_data={USER_KEY: user}),
        config,
        AsyncMock(return_value=None),
        AsyncMock(return_value=active),
        AsyncMock(return_value=owned),
        AsyncMock(return_value=trial),
        None,
        SimpleNamespace(system=AsyncMock(return_value=shop)),
        SimpleNamespace(system=AsyncMock(return_value=SimpleNamespace(enabled=True))),
        SimpleNamespace(execute=AsyncMock(return_value=[])),
        await read_translator_hub(config),
        cache,
    )
    assert data["menu_text"] == profile["text"]
    keyboard = await MenuKeyboard(window_key="menu.main")._render_keyboard(data, None)
    assert any(
        b.url and b.url.startswith("https://t.me/test_support") for row in keyboard for b in row
    )
    assert any(
        b.callback_data and b.callback_data.endswith(":tasks") for row in keyboard for b in row
    ) == bool(profile["earning"])
    if data["connectable"]:
        assert any(b.url == data["connect_url"] for row in keyboard for b in row)
    if user.language == Locale.RU:
        assert "Профиль" in data["menu_text"]


async def check_user(session, user):
    profile = await ui(user, "menu")
    assert profile
    await native_menu(session, user, profile)
    assert len(profile["buttons"]) == 3
    assert "Действует до" not in profile["text"]
    assert "Valid until" not in profile["text"]
    data = {"buttons": [], "fork": profile}
    rows = await MenuKeyboard(window_key="menu.main")._render_keyboard(data, None)
    assert [len(row) for row in rows[:2]] == [2, 1] and rows[1][0].style == "success"
    assert all(button.url for row in rows[:2] for button in row)
    menu = await session.scalar(text("SELECT menu FROM tobevpn.settings WHERE id=1"))
    for button in rows[0]:
        assert any(
            original["text"] == button.text and original["payload"] == button.url
            for original in menu["buttons"]
        )
    tested_task = False
    for page in ("tasks", "help", "rules", "paysupport", "language"):
        result = await ui(user, page)
        assert result is not None
        if page == "tasks" and result.get("tasks"):
            item = result["tasks"][0]["id"]
            task = await ui(user, "task", item=item)
            assert task["channel"] and task["url"]
            denied = await ui(user, "check", item=item)
            assert denied and not denied["ok"]
            tested_task = True
        if page == "language":
            assert {row["locale"] for row in result["choices"]} == {"ru", "en"}
    repo = UserRepository(session)
    case = RegisterTelegramUserUseCase(repo, None, None, None)
    for choice, opposite in ((Locale.EN, Locale.RU), (Locale.RU, Locale.EN)):
        screen = await ui(user, "language", language=choice.value)
        assert any(c["locale"] == choice.value and "✅" in c["label"] for c in screen["choices"])
        session.expire_all()
        current = await repo.find_by_id(user.id)
        assert current.language == choice
        updated = await case._sync_profile(
            current,
            RegisterTelegramUserDto(
                telegram_id=current.telegram_id,
                name=current.name,
                username=current.username,
                language=opposite,
                sync_language=True,
            ),
        )
        assert updated.language == choice
        await session.rollback()
    assert await ui(user, "language", language="de") is None
    return tested_task


async def main():
    setup_routers(Router())
    config = AppConfig.get()
    async with standalone_session(config) as session:
        assert await session.scalar(text("select count(*) from fork_import.assets")) == 4
        await check_texts(session, config)
        original = httpx.AsyncClient.post

        async def loopback(client, url, **kwargs):
            assert url == "http://tobevpn:8010/internal/telegram-ui"
            result = await original(client, url.replace("tobevpn", "127.0.0.1"), **kwargs)
            assert result.status_code in {200, 422}, (result.status_code, kwargs["json"]["page"])
            return result

        with patch.object(httpx.AsyncClient, "post", loopback):
            task_checks = []
            for state in ("ACTIVE", "EXPIRED", "LIMITED", "NONE"):
                uid = await session.scalar(
                    text("""SELECT u.id FROM tobevpn.users u
                    LEFT JOIN tobevpn.subscriptions s ON s.id=u.current_subscription_id
                    WHERE NOT u.is_blocked AND NOT u.is_bot_blocked AND u.role='USER'
                    AND coalesce(s.status::text,'NONE')=:state ORDER BY u.id LIMIT 1"""),
                    {"state": state},
                )
                assert uid
                user = await UserRepository(session).find_by_id(uid)
                task_checks.append(await check_user(session, user))
            assert any(task_checks), "No task tested"
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

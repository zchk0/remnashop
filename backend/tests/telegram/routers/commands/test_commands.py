from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from fluentogram import TranslatorHub

from app.core.constants import USER_KEY
from app.core.enums import Locale
from app.modules.users import UserDto
from app.telegram.i18n import build_translator_hub
from app.telegram.routers.commands.getters import help_getter, language_getter
from app.telegram.routers.commands.handlers import on_language_selected
from tests.seeded_translations import seeded_fluent_source


@pytest.fixture(scope="module")
def hub() -> TranslatorHub:
    locales = [Locale.EN, Locale.RU]
    sources = {locale: seeded_fluent_source(locale, "menu.ftl") for locale in locales}
    return build_translator_hub(locales, sources, Locale.RU)


def _manager(locale: Locale) -> MagicMock:
    user = UserDto(id=1, name="c", telegram_id=471960591, language=locale)
    return MagicMock(middleware_data={USER_KEY: user})


async def test_the_list_marks_the_current_language(hub: TranslatorHub) -> None:
    data = await language_getter.__dishka_orig_func__(  # type: ignore[attr-defined]
        dialog_manager=_manager(Locale.EN), i18n=hub
    )
    assert data["languages"] == [
        {"id": "ru", "label": "Русский"},
        {"id": "en", "label": "✅ English"},
    ]
    assert "Bot language" in data["text"]


async def test_a_picked_language_is_used_at_once(hub: TranslatorHub) -> None:
    manager = _manager(Locale.EN)
    user = manager.middleware_data[USER_KEY]
    save = AsyncMock(return_value=user.model_copy(update={"language": Locale.RU}))
    await on_language_selected.__dishka_orig_func__(  # type: ignore[attr-defined]
        MagicMock(), MagicMock(), manager, "ru", set_own_language=save
    )
    save.assert_awaited_once_with(user, Locale.RU)
    data = await language_getter.__dishka_orig_func__(  # type: ignore[attr-defined]
        dialog_manager=manager, i18n=hub
    )
    assert "Выберите язык" in data["text"]


async def _help(hub: TranslatorHub, contact: Optional[str]) -> dict[str, Any]:
    shop = SimpleNamespace(support_link=contact)
    data: dict[str, Any] = await help_getter.__dishka_orig_func__(  # type: ignore[attr-defined]
        dialog_manager=_manager(Locale.RU),
        get_shop_settings=MagicMock(system=AsyncMock(return_value=shop)),
        i18n=hub,
    )
    return data


async def test_help_opens_support_with_the_customers_code(hub: TranslatorHub) -> None:
    data = await _help(hub, "https://t.me/help")
    assert "связаться с поддержкой" in data["text"]
    assert data["contact_url"].startswith("https://t.me/help?text=")
    assert "471960591" in data["contact_url"]
    assert "%3C" not in data["contact_url"]


async def test_help_without_a_contact_has_no_button(hub: TranslatorHub) -> None:
    data = await _help(hub, None)
    assert data["contact_url"] == ""
    assert "не настроен" in data["text"]

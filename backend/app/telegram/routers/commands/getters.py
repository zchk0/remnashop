from typing import Any

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from fluentogram import TranslatorHub

from app.core.constants import USER_KEY
from app.modules.settings import GetShopSettingsUseCase
from app.modules.users import UserDto
from app.telegram.dialogs.rendering import label_with_icon, render_window_text
from app.telegram.fork_ui import support_link
from app.telegram.i18n import get_translator
from app.telegram.routers.menu.getters import support_request


@inject
async def language_getter(
    dialog_manager: DialogManager,
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    languages = []
    for locale in sorted(i18n.translators_map, key=lambda code: (code != i18n.root_locale, code)):
        # every language under its own name
        name = i18n.get_translator_by_locale(locale).get("btn-language.name")
        mark = "✅ " if locale == user.language.value else ""
        languages.append({"id": locale, "label": f"{mark}{name}"})
    return {
        "text": render_window_text(runner, "msg-language"),
        "languages": languages,
        "menu_text": label_with_icon(runner, "btn-tasks.menu"),
    }


@inject
async def help_getter(
    dialog_manager: DialogManager,
    get_shop_settings: FromDishka[GetShopSettingsUseCase],
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    contact = (await get_shop_settings.system()).support_link or ""
    return {
        "text": render_window_text(runner, "msg-help" if contact else "msg-help-no-contact"),
        "contact_url": support_link(contact, support_request(runner, user)),
        "support_text": label_with_icon(runner, "btn-menu.support"),
        "menu_text": label_with_icon(runner, "btn-tasks.menu"),
    }

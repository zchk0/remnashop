import re
from html import escape
from typing import Any

from adaptix import Retort
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button, Select
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto import MenuButtonDto, TelegramUserDto
from src.core.constants import USER_KEY
from src.telegram.states import RemnashopMenuEditor

_PACK_LINK = re.compile(r"https://t\.me/addemoji/(?P<name>[A-Za-z0-9_]{1,64})/?")


def _emoji_tag(emoji_id: str, emoji: str) -> str:
    return f'<tg-emoji emoji-id="{emoji_id}">{escape(emoji)}</tg-emoji>'


async def _select_icon(manager: DialogManager, retort: Retort, icon: str | None) -> None:
    button = retort.load(manager.dialog_data["button"], MenuButtonDto)
    button.premium_emoji = icon
    manager.dialog_data["button"] = retort.dump(button)
    manager.dialog_data.pop("pack_icons", None)
    await manager.switch_to(RemnashopMenuEditor.BUTTON)


def _can_edit(manager: DialogManager) -> bool:
    return PermissionPolicy.has_permission(
        manager.middleware_data[USER_KEY], Permission.SETTINGS_MENU
    )


@inject
async def on_emoji_input(
    message: Message,
    widget: MessageInput,
    manager: DialogManager,
    bot: FromDishka[Bot],
    retort: FromDishka[Retort],
    notifier: FromDishka[Notifier],
) -> None:
    if not _can_edit(manager):
        return
    manager.show_mode = ShowMode.EDIT
    text = (message.text or "").strip()
    entities = message.entities or []
    if message.text and len(entities) == 1:
        entity = entities[0]
        if (
            entity.type == "custom_emoji"
            and entity.custom_emoji_id
            and entity.custom_emoji_id.isdigit()
            and entity.extract_from(message.text) == text
        ):
            await _select_icon(manager, retort, _emoji_tag(entity.custom_emoji_id, text))
            return

    link = _PACK_LINK.fullmatch(text)
    icons = None
    if link:
        try:
            pack = await bot.get_sticker_set(link.group("name"))
        except TelegramAPIError:
            pass
        else:
            if pack.sticker_type == "custom_emoji":
                icons = {
                    sticker.custom_emoji_id: _emoji_tag(
                        sticker.custom_emoji_id, sticker.emoji or ""
                    )
                    for sticker in pack.stickers
                    if sticker.custom_emoji_id and sticker.custom_emoji_id.isdigit()
                }
    if not icons:
        user: TelegramUserDto = manager.middleware_data[USER_KEY]
        await notifier.notify_user(user, i18n_key="ntf-menu-emoji-unavailable")
        return
    manager.dialog_data["pack_icons"] = icons
    await manager.switch_to(RemnashopMenuEditor.EMOJI_PACK)


async def emoji_pack_getter(dialog_manager: DialogManager, **kwargs: Any) -> dict[str, Any]:
    icons = dialog_manager.dialog_data.get("pack_icons", {})
    return {
        "icons": [
            {"id": key, "label": f"{label}{index}"}
            for index, (key, label) in enumerate(icons.items(), 1)
        ]
    }


@inject
async def on_emoji_select(
    callback: CallbackQuery,
    widget: Select,
    manager: DialogManager,
    selected: str,
    retort: FromDishka[Retort],
) -> None:
    icon = manager.dialog_data.get("pack_icons", {}).get(selected)
    if icon and _can_edit(manager):
        await _select_icon(manager, retort, icon)
    await callback.answer()


@inject
async def on_emoji_clear(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    retort: FromDishka[Retort],
) -> None:
    if _can_edit(manager):
        await _select_icon(manager, retort, None)
    await callback.answer()

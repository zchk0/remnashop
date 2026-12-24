"""The fork's own parts of the customer menu."""

from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from aiogram.enums import ContentType
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram_dialog.api.entities import MediaAttachment
from aiogram_dialog.api.internal import RawKeyboard

from app.core.config import AppConfig
from app.telegram.dialogs.keyboard import ConfigKeyboard
from app.telegram.states import Tasks


def support_link(url: str, text: str) -> str:
    if text and url.startswith("https://t.me/") and "?" not in url:
        return url + "?text=" + quote(text, safe="")
    return url


def photo(config: AppConfig, section: str) -> Optional[MediaAttachment]:
    relative = "ru/earning.png" if section == "tasks" else "default.jpg"
    path = Path(config.media_dir) / "fork" / "banners" / relative
    if section == "tasks" and not path.is_file():
        return photo(config, "menu")
    return MediaAttachment(type=ContentType.PHOTO, path=path) if path.is_file() else None


class MenuKeyboard(ConfigKeyboard):
    async def _render_keyboard(self, data: dict, manager: Any) -> RawKeyboard:
        keyboard = await super()._render_keyboard(data, manager)
        if tasks := data.get("tasks_button"):
            keyboard.append(
                [
                    InlineKeyboardButton(
                        text=tasks["text"],
                        style=tasks["style"],
                        callback_data=self._item_callback_data("tasks"),
                    )
                ]
            )
        return keyboard

    async def _process_item_callback(
        self, callback: CallbackQuery, item_id: str, dialog: Any, manager: Any
    ) -> bool:
        if item_id == "tasks":
            await manager.start(Tasks.LIST)
            return True
        return await super()._process_item_callback(callback, item_id, dialog, manager)

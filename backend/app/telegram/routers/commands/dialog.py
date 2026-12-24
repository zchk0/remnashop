from aiogram import F
from aiogram.enums import ParseMode
from aiogram_dialog import Dialog, StartMode, Window
from aiogram_dialog.widgets.kbd import Column, Select, Start, Url
from aiogram_dialog.widgets.text import Format

from app.telegram.dialogs.rendering import LabelIcon
from app.telegram.routers.commands.getters import help_getter, language_getter
from app.telegram.routers.commands.handlers import on_language_selected
from app.telegram.states import Commands, MainMenu

language = Window(
    Format("{text}"),
    Column(
        Select(
            Format("{item[label]}"),
            id="language",
            item_id_getter=lambda item: item["id"],
            items="languages",
            on_click=on_language_selected,
        )
    ),
    Start(
        Format("{menu_text}"),
        style=LabelIcon("menu_text"),
        id="menu",
        state=MainMenu.MAIN,
        mode=StartMode.RESET_STACK,
    ),
    parse_mode=ParseMode.HTML,
    state=Commands.LANGUAGE,
    getter=language_getter,
)

help_window = Window(
    Format("{text}"),
    Url(
        Format("{support_text}"),
        Format("{contact_url}"),
        style=LabelIcon("support_text"),
        when=F["contact_url"],
    ),
    Start(
        Format("{menu_text}"),
        style=LabelIcon("menu_text"),
        id="menu",
        state=MainMenu.MAIN,
        mode=StartMode.RESET_STACK,
    ),
    parse_mode=ParseMode.HTML,
    state=Commands.HELP,
    getter=help_getter,
)

router = Dialog(language, help_window)

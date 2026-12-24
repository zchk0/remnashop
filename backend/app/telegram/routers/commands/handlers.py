from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from app.core.constants import USER_KEY
from app.core.enums import Locale
from app.modules.users import SetOwnLanguageUseCase
from app.telegram.states import Commands

router = Router(name=__name__)


@router.message(Command("language"))
async def on_language_command(message: Message, dialog_manager: DialogManager) -> None:
    await dialog_manager.start(
        Commands.LANGUAGE, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


@router.message(Command("help"))
async def on_help_command(message: Message, dialog_manager: DialogManager) -> None:
    await dialog_manager.start(
        Commands.HELP, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


@inject
async def on_language_selected(
    callback: CallbackQuery,
    widget: Any,
    dialog_manager: DialogManager,
    item_id: str,
    set_own_language: FromDishka[SetOwnLanguageUseCase],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    # the window is drawn again in the language just picked
    dialog_manager.middleware_data[USER_KEY] = await set_own_language(user, Locale(item_id))

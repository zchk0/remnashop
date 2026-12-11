from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier
from src.application.dto import TelegramUserDto
from src.application.use_cases.remnawave.commands.rename_device import (
    DeviceUnavailableError,
    RenameDevice,
    RenameDeviceDto,
)
from src.core.constants import USER_KEY
from src.telegram.states import MainMenu


async def _rename(
    manager: DialogManager, rename_device: RenameDevice, notifier: Notifier, name: str | None
) -> None:
    user: TelegramUserDto = manager.middleware_data[USER_KEY]
    device = manager.dialog_data["selected_device"]
    try:
        await rename_device(
            user,
            RenameDeviceDto(
                hwid=device["hwid"], name=name, subscription_id=device["subscription_id"]
            ),
        )
    except DeviceUnavailableError:
        await notifier.notify_user(user, i18n_key="ntf-device-unavailable")
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-device-name-invalid")
        return
    await manager.switch_to(MainMenu.DEVICES)


@inject
async def on_device_name_input(
    message: Message,
    widget: MessageInput,
    manager: DialogManager,
    rename_device: FromDishka[RenameDevice],
    notifier: FromDishka[Notifier],
) -> None:
    if message.text is not None:
        manager.show_mode = ShowMode.EDIT
        await _rename(manager, rename_device, notifier, message.text)


@inject
async def on_device_name_clear(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    rename_device: FromDishka[RenameDevice],
    notifier: FromDishka[Notifier],
) -> None:
    await _rename(manager, rename_device, notifier, None)
    await callback.answer()

"""Only the private chat's authenticated sender may bind a device."""

import re
from typing import Final

from aiogram.enums import ParseMode
from aiogram.types import Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from fluentogram import TranslatorRunner

from app.modules.tobevpn import (
    ConfirmDeviceSignInDto,
    ConfirmDeviceSignInUseCase,
    DeviceSignInOutcome,
)
from app.modules.users import UserDto
from app.telegram.dialogs.rendering import render_window_text
from app.telegram.states import MainMenu, TrialCheck

_TEXTS: Final[dict[DeviceSignInOutcome, str]] = {
    DeviceSignInOutcome.DONE: "msg-device-sign-in-done",
    DeviceSignInOutcome.ALREADY_USED: "msg-device-sign-in-already-used",
    DeviceSignInOutcome.DEVICE_LIMIT: "msg-device-sign-in-limit",
    DeviceSignInOutcome.TRIAL_USED: "msg-device-sign-in-trial-used",
    DeviceSignInOutcome.NO_TRIAL_PLAN: "msg-device-sign-in-no-trial-plan",
    DeviceSignInOutcome.TRIAL_FAILED: "msg-device-sign-in-trial-failed",
    DeviceSignInOutcome.CAPTCHA_REQUIRED: "msg-device-sign-in-captcha",
    DeviceSignInOutcome.FAILED: "msg-device-sign-in-failed",
}


async def device_start(
    message: Message,
    user: UserDto,
    dialog_manager: DialogManager,
    confirm_device_sign_in: ConfirmDeviceSignInUseCase,
    runner: TranslatorRunner,
) -> bool:
    """True when the start link was an app's sign-in and got its answer."""
    if (
        message.chat.type != "private"
        or not message.from_user
        or message.from_user.is_bot
        or message.from_user.id != user.telegram_id
        or user.is_blocked
    ):
        return False
    parts = (message.text or "").split()
    if len(parts) != 2 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", parts[1]):
        return False
    if parts[1].startswith(("webauth", "ad", "ref", "promo", "buy_", "plan", "invite")):
        return False
    result = await confirm_device_sign_in(user, ConfirmDeviceSignInDto(token=parts[1]))
    if result.outcome is DeviceSignInOutcome.UNKNOWN_TOKEN:
        return False
    text = render_window_text(runner, _TEXTS[result.outcome], device_limit=result.device_limit)
    await message.answer(text, parse_mode=ParseMode.HTML)
    if result.outcome is DeviceSignInOutcome.CAPTCHA_REQUIRED:
        # over the menu, so "Back" lands there
        await dialog_manager.start(
            MainMenu.MAIN, mode=StartMode.RESET_STACK, show_mode=ShowMode.NO_UPDATE
        )
        await dialog_manager.start(TrialCheck.MAIN, show_mode=ShowMode.SEND)
    return True

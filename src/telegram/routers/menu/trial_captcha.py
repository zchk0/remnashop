import asyncio
from typing import Any

from aiogram.enums import ContentType
from aiogram.types import CallbackQuery
from aiogram_dialog import DialogManager, Window
from aiogram_dialog.api.entities import MediaAttachment
from aiogram_dialog.widgets.kbd import Group, Select, SwitchTo
from aiogram_dialog.widgets.media import DynamicMedia
from aiogram_dialog.widgets.text import Format
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger
from redis.exceptions import RedisError

from src.application.common import TranslatorRunner
from src.application.dto import TelegramUserDto
from src.application.services.trial_captcha import POOL, CaptchaResult, TrialCaptcha
from src.core.constants import USER_KEY
from src.telegram.states import MainMenu

from .handlers import on_get_trial
from .trial_captcha_image import image_path


@inject
async def captcha_getter(
    dialog_manager: DialogManager,
    captcha: FromDishka[TrialCaptcha],
    runner: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    data: dict[str, Any] = {"back": runner.get("btn-back.general"), "options": []}
    try:
        challenge = await captcha.challenge(user.id)
        if challenge is None:
            data["text"] = runner.get("msg-trial-captcha-cooldown")
            return data
        attempts = await captcha.attempts_left(user.id)
        data["image"] = MediaAttachment(
            ContentType.PHOTO, path=await asyncio.to_thread(image_path, challenge)
        )
        data["text"] = runner.get("msg-trial-captcha", attempts=attempts)
        # the emoji is the label: nothing to translate; its pool index keeps callback data ASCII
        data["options"] = [
            {"id": f"{challenge.nonce}-{POOL.index(emoji)}", "label": emoji}
            for emoji in challenge.options
        ]
    except (RedisError, OSError, ValueError):
        logger.warning(f"{user.log} Trial CAPTCHA unavailable")
        data["text"] = runner.get("msg-trial-captcha-unavailable")
    return data


@inject
async def on_answer(
    callback: CallbackQuery,
    widget: Select[str],
    dialog_manager: DialogManager,
    item_id: str,
    captcha: FromDishka[TrialCaptcha],
    runner: FromDishka[TranslatorRunner],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    nonce, _, index = item_id.partition("-")
    if not index.isdigit() or int(index) >= len(POOL):
        await callback.answer()
        return
    try:
        result = await captcha.answer(user.id, nonce, POOL[int(index)])
    except RedisError:
        text = runner.get("ntf-trial-captcha.unavailable")
        await callback.answer(text, show_alert=True)
        return
    if result == CaptchaResult.PASSED:
        data = dialog_manager.start_data
        if isinstance(data, dict) and (code := data.get("trial_code")):
            dialog_manager.dialog_data["trial_code"] = code
        await on_get_trial(callback, widget, dialog_manager)  # type: ignore[no-untyped-call]
        return
    text = runner.get(f"ntf-trial-captcha.{result.value.lower()}")
    await callback.answer(text, show_alert=result == CaptchaResult.COOLDOWN)


captcha_window = Window(
    DynamicMedia("image", when="image"),
    Format("{text}"),
    Group(
        Select(
            Format("{item[label]}"),
            id="trial_answer",
            item_id_getter=lambda item: item["id"],
            items="options",
            on_click=on_answer,  # type: ignore[arg-type]
        ),
        width=4,
    ),
    SwitchTo(Format("{back}"), id="trial_back", state=MainMenu.MAIN),
    state=MainMenu.CAPTCHA,
    getter=captcha_getter,
)

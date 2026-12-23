from typing import Any, Final, Optional

from aiogram_dialog import DialogManager
from aiogram_dialog.api.entities import MediaAttachment
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from fluentogram import TranslatorHub, TranslatorRunner

from app.core.config import AppConfig
from app.core.constants import USER_KEY
from app.core.enums import Locale
from app.core.utils.telegram_text import premium_emoji_glyphs
from app.modules.settings import GetShopSettingsUseCase
from app.modules.tasker import ListAvailableTasksUseCase, TaskRewardDto
from app.modules.users import UserDto
from app.telegram.dialogs.rendering import (
    TrustedHtml,
    banner_within_caption,
    label_with_icon,
    render_window_text,
)
from app.telegram.fork_ui import photo, support_link
from app.telegram.i18n import get_translator

TASK_ID_KEY: Final[str] = "task_id"


def reward_lines(runner: TranslatorRunner, reward: TaskRewardDto) -> TrustedHtml:
    lines = []
    if reward.days:
        lines.append(render_window_text(runner, "frg-tasks-reward-days", days=reward.days))
    if reward.reset_traffic:
        lines.append(render_window_text(runner, "frg-tasks-reward-reset"))
    if reward.discount:
        lines.append(
            render_window_text(runner, "frg-tasks-reward-discount", discount=reward.discount)
        )
    return TrustedHtml("\n".join(lines))


def _banner(config: AppConfig, user: UserDto, text: str) -> Optional[MediaAttachment]:
    # the section's picture has Russian text on it
    section = "tasks" if user.language is Locale.RU else "menu"
    return banner_within_caption(photo(config, section), text)


@inject
async def task_list_getter(
    dialog_manager: DialogManager,
    config: FromDishka[AppConfig],
    list_available_tasks: FromDishka[ListAvailableTasksUseCase],
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    available = await list_available_tasks(user)
    text = render_window_text(runner, "msg-tasks-list", tasks_count=len(available.tasks))
    return {
        "text": text,
        "banner": _banner(config, user, text),
        "tasks": [{"id": task.id, "label": task.title} for task in available.tasks],
        "is_allowed": available.is_allowed,
        "advertise_text": label_with_icon(runner, "btn-tasks.advertise"),
        "menu_text": label_with_icon(runner, "btn-tasks.menu"),
    }


@inject
async def task_getter(
    dialog_manager: DialogManager,
    config: FromDishka[AppConfig],
    list_available_tasks: FromDishka[ListAvailableTasksUseCase],
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    task_id = dialog_manager.dialog_data.get(TASK_ID_KEY)
    available = await list_available_tasks(user)
    task = next((item for item in available.tasks if item.id == task_id), None)
    text = (
        render_window_text(
            runner, "msg-tasks-task", title=task.title, reward=reward_lines(runner, task.reward)
        )
        if task is not None
        else render_window_text(runner, "msg-tasks-gone")
    )
    return {
        "text": text,
        "banner": _banner(config, user, text),
        "is_available": task is not None,
        "channel_url": task.channel_url if task is not None else "",
        "open_text": label_with_icon(runner, "btn-tasks.open-channel"),
        "check_text": label_with_icon(runner, "btn-tasks.check"),
        "back_text": label_with_icon(runner, "btn-back.general"),
    }


@inject
async def advertise_getter(
    dialog_manager: DialogManager,
    config: FromDishka[AppConfig],
    list_available_tasks: FromDishka[ListAvailableTasksUseCase],
    get_shop_settings: FromDishka[GetShopSettingsUseCase],
    i18n: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    runner = get_translator(i18n, user)
    available = await list_available_tasks(user)
    shop = await get_shop_settings.system()
    contact = (
        f"https://t.me/{shop.support_telegram}" if shop.support_telegram else shop.support_url or ""
    )
    if available.is_allowed:
        text = render_window_text(
            runner, "msg-tasks-advertise", price=available.settings.subscriber_price
        )
    else:
        text = render_window_text(runner, "msg-tasks-list", tasks_count=0)
        contact = ""
    request = premium_emoji_glyphs(runner.get("ntf-tasks.advertise-request"))
    return {
        "text": text,
        "banner": _banner(config, user, text),
        "contact_url": support_link(contact, request),
        "support_text": label_with_icon(runner, "btn-menu.support"),
        "back_text": label_with_icon(runner, "btn-back.general"),
    }

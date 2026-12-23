from typing import Any, Final

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from fluentogram import TranslatorHub

from app.core.constants import USER_KEY
from app.core.utils.telegram_text import premium_emoji_glyphs
from app.modules.tasker import ClaimTaskRewardDto, ClaimTaskRewardUseCase, TaskClaimOutcome
from app.modules.users import UserDto
from app.telegram.i18n import get_translator
from app.telegram.notice import answer_notice
from app.telegram.routers.tasks.getters import TASK_ID_KEY
from app.telegram.states import Tasks

# the task's window has nothing more to offer after these
_LEAVES_TASK: Final[frozenset[TaskClaimOutcome]] = frozenset(
    {
        TaskClaimOutcome.DONE,
        TaskClaimOutcome.UNAVAILABLE,
        TaskClaimOutcome.FULL,
        TaskClaimOutcome.ALREADY_CLAIMED,
    }
)

router = Router(name=__name__)


def outcome_key(outcome: TaskClaimOutcome) -> str:
    return f"ntf-tasks.{outcome.value.replace('_', '-')}"


@router.message(Command("tasks"))
async def on_tasks_command(message: Message, dialog_manager: DialogManager) -> None:
    await dialog_manager.start(
        Tasks.LIST, mode=StartMode.RESET_STACK, show_mode=ShowMode.DELETE_AND_SEND
    )


async def on_task_selected(
    callback: CallbackQuery, widget: Any, dialog_manager: DialogManager, item_id: str
) -> None:
    dialog_manager.dialog_data[TASK_ID_KEY] = int(item_id)
    await dialog_manager.switch_to(Tasks.TASK)


@inject
async def on_task_check(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    claim_task_reward: FromDishka[ClaimTaskRewardUseCase],
    i18n: FromDishka[TranslatorHub],
) -> None:
    user: UserDto = dialog_manager.middleware_data[USER_KEY]
    task_id = dialog_manager.dialog_data[TASK_ID_KEY]
    outcome = await claim_task_reward(user, ClaimTaskRewardDto(task_id=task_id))
    if outcome in _LEAVES_TASK:
        await dialog_manager.switch_to(Tasks.LIST)
    text = get_translator(i18n, user).get(outcome_key(outcome))
    try:
        await callback.answer(premium_emoji_glyphs(text), show_alert=True)
    except TelegramAPIError:
        # Telegram drops a press left unanswered for long, and the panel may take its time
        await answer_notice(callback.message, text, keep=True)

from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram_dialog import StartMode

from app.core.constants import USER_KEY
from app.core.enums import Locale
from app.modules.tasker import TaskClaimOutcome, TaskRewardDto
from app.modules.tasker.dto import AvailableTaskDto, AvailableTasksDto, TaskerSettingsDto
from app.modules.users import UserDto
from app.telegram import fork_ui
from app.telegram.routers.tasks import handlers
from app.telegram.routers.tasks.getters import advertise_getter, task_getter, task_list_getter
from app.telegram.states import Tasks
from tests.seeded_translations import seeded_hub

_TASK = AvailableTaskDto(
    id=4,
    title="News <b>",
    channel_url="https://t.me/x",
    reward=TaskRewardDto(days=3, reset_traffic=True, discount=10),
)


def _available(*tasks: AvailableTaskDto, is_allowed: bool = True) -> AsyncMock:
    return AsyncMock(
        return_value=AvailableTasksDto(
            settings=TaskerSettingsDto(subscriber_price="10 ₽"),
            is_allowed=is_allowed,
            has_subscription=True,
            tasks=tasks,
        )
    )


def _manager(locale: Locale = Locale.RU, **dialog_data: Any) -> MagicMock:
    user = UserDto(id=1, name="c", telegram_id=46, language=locale)
    manager = MagicMock(middleware_data={USER_KEY: user}, dialog_data=dialog_data)
    manager.start, manager.switch_to = AsyncMock(), AsyncMock()
    return manager


async def _get(getter: Any, config: Any, manager: MagicMock, available: AsyncMock) -> Any:
    locale = manager.middleware_data[USER_KEY].language
    extra = {}
    if getter is advertise_getter:
        shop = SimpleNamespace(support_telegram="help", support_url=None)
        extra["get_shop_settings"] = MagicMock(system=AsyncMock(return_value=shop))
    return await getter.__dishka_orig_func__(
        dialog_manager=manager,
        config=config,
        list_available_tasks=available,
        i18n=seeded_hub(locale),
        **extra,
    )


@pytest.mark.parametrize("locale", [Locale.RU, Locale.EN])
async def test_the_windows_render_in_both_languages(config: Any, locale: Locale) -> None:
    manager = _manager(locale, task_id=4)
    listed = await _get(task_list_getter, config, manager, _available(_TASK))
    assert listed["tasks"] == [{"id": 4, "label": "News <b>"}]
    assert "<b>1</b></blockquote>" in listed["text"]

    empty = await _get(task_list_getter, config, manager, _available(is_allowed=False))
    assert "<b>0</b>" not in empty["text"]
    assert empty["is_allowed"] is False

    task = await _get(task_getter, config, manager, _available(_TASK))
    assert "News &lt;b&gt;" in task["text"]
    assert "+3 " in task["text"]
    assert "10%" in task["text"]
    assert task["is_available"] is True

    offer = await _get(advertise_getter, config, manager, _available())
    assert "10 ₽" in offer["text"]
    assert offer["contact_url"].startswith("https://t.me/help?text=")


async def test_a_task_gone_since_the_list_was_shown(config: Any) -> None:
    data = await _get(task_getter, config, _manager(task_id=9), _available(_TASK))
    assert (data["is_available"], data["channel_url"]) == (False, "")


@pytest.mark.parametrize("locale", [Locale.RU, Locale.EN])
def test_every_outcome_has_an_answer_that_fits_an_alert(locale: Locale) -> None:
    runner = seeded_hub(locale).get_translator_by_locale(locale.value)
    for outcome in TaskClaimOutcome:
        # Telegram's limit for an alert
        assert 0 < len(runner.get(handlers.outcome_key(outcome))) <= 200


async def _check(outcome: TaskClaimOutcome, answer_error: Optional[Exception] = None) -> Any:
    manager = _manager(task_id=4)
    callback = MagicMock(answer=AsyncMock(side_effect=answer_error))
    claim = AsyncMock(return_value=outcome)
    await handlers.on_task_check.__dishka_orig_func__(  # type: ignore[attr-defined]
        callback, MagicMock(), manager, claim_task_reward=claim, i18n=seeded_hub(Locale.RU)
    )
    assert claim.await_args.args[1].task_id == 4
    return manager, callback


async def test_a_given_reward_returns_to_the_list() -> None:
    manager, callback = await _check(TaskClaimOutcome.DONE)
    manager.switch_to.assert_awaited_once_with(Tasks.LIST)
    assert callback.answer.await_args.kwargs == {"show_alert": True}


async def test_a_missing_membership_keeps_the_task_open() -> None:
    manager, _ = await _check(TaskClaimOutcome.NOT_SUBSCRIBED)
    manager.switch_to.assert_not_awaited()


async def test_a_press_telegram_forgot_is_answered_with_a_message(monkeypatch: Any) -> None:
    notice = AsyncMock()
    monkeypatch.setattr(handlers, "answer_notice", notice)
    error = TelegramBadRequest(method=MagicMock(), message="query is too old")
    await _check(TaskClaimOutcome.DONE, error)
    notice.assert_awaited_once()


@pytest.mark.parametrize("item", ["tasks", "task:7", "check", "advertise", "next", "prev"])
async def test_buttons_sent_before_the_move_open_the_new_list(item: str, monkeypatch: Any) -> None:
    old_service = AsyncMock()
    monkeypatch.setattr(fork_ui, "ui", old_service)
    manager = _manager()
    callback = MagicMock()
    callback.from_user.id = 46
    keyboard = fork_ui.PageKeyboard(id="forkpage")
    assert await keyboard._process_item_callback(callback, item, MagicMock(), manager)
    manager.start.assert_awaited_once_with(Tasks.LIST, mode=StartMode.RESET_STACK)
    old_service.assert_not_awaited()


async def test_the_menu_shows_the_button_while_the_old_service_is_silent() -> None:
    keyboard = fork_ui.MenuKeyboard(window_key="menu.main")
    data = {"buttons": [], "tasks_button": {"text": "Earn", "style": None}}
    rows = await keyboard._render_keyboard(data, MagicMock())
    [[button]] = rows
    assert button.text == "Earn"
    manager = _manager()
    assert await keyboard._process_item_callback(MagicMock(), "tasks", MagicMock(), manager)
    manager.start.assert_awaited_once_with(Tasks.LIST)

from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage
from aiogram.types import CallbackQuery, InaccessibleMessage, Message

from app.core.enums import PurchaseType
from app.modules.users import UserDto
from app.telegram.dialogs.context import SELECTED_SUBSCRIPTION_KEY
from app.telegram.routers.customer_notifications.handlers import (
    on_notification_close,
    on_notification_menu,
    on_notification_renew,
)
from app.telegram.states import MainMenu, Purchase


async def _press(data: str, subscriptions: list[Any]) -> dict[str, Any]:
    callback = MagicMock(spec=CallbackQuery)
    callback.data = data
    callback.answer = AsyncMock()
    dialog_manager = MagicMock(start=AsyncMock())
    await on_notification_renew(
        callback,
        UserDto(id=1, name="c", telegram_id=5),
        dialog_manager,
        AsyncMock(return_value=subscriptions),
    )
    state, *_ = dialog_manager.start.await_args.args
    assert state == Purchase.PLAN
    return dialog_manager.start.await_args.kwargs["data"]


@pytest.mark.parametrize(
    ("is_trial", "subscription_id", "renews"),
    [(False, 7, True), (True, 7, False), (False, 8, False)],
)
async def test_renew_button_renews_only_an_owned_paid_subscription(
    is_trial: bool, subscription_id: int, renews: bool
) -> None:
    data = await _press(f"cn:renew:{subscription_id}", [MagicMock(id=7, is_trial=is_trial)])

    expected: dict[str, Optional[Any]] = (
        {"purchase_type": PurchaseType.RENEW.value, SELECTED_SUBSCRIPTION_KEY: 7}
        if renews
        else {"purchase_type": PurchaseType.NEW.value}
    )
    assert data == expected


def _message(*, delete: bool, edit: bool) -> MagicMock:
    refused = TelegramBadRequest(DeleteMessage(chat_id=1, message_id=1), "can't be deleted")
    return MagicMock(
        spec=Message,
        delete=AsyncMock(side_effect=None if delete else refused),
        edit_reply_markup=AsyncMock(side_effect=None if edit else refused),
    )


@pytest.mark.parametrize(
    ("message", "told"),
    [
        (_message(delete=True, edit=True), False),
        # a double tap: the first one deleted it
        (_message(delete=False, edit=False), False),
        (_message(delete=False, edit=True), True),
        (MagicMock(spec=InaccessibleMessage), True),
    ],
    ids=["deleted", "double-tap", "undeletable", "inaccessible"],
)
async def test_close_tells_when_the_message_stays(message: MagicMock, told: bool) -> None:
    callback = MagicMock(spec=CallbackQuery, message=message, answer=AsyncMock())
    runner = MagicMock(get=lambda key: key)
    i18n = MagicMock(get_translator_by_locale=MagicMock(return_value=runner))

    await on_notification_close(callback, UserDto(id=1, name="a", telegram_id=5), i18n)

    if told:
        callback.answer.assert_awaited_once_with("ntf-message-not-deleted", show_alert=True)
    else:
        callback.answer.assert_awaited_once_with()


async def test_menu_button_opens_the_main_menu_without_starting_a_purchase() -> None:
    callback = MagicMock(spec=CallbackQuery)
    callback.answer = AsyncMock()
    dialog_manager = MagicMock(start=AsyncMock())

    await on_notification_menu(callback, dialog_manager)

    (call,) = dialog_manager.start.await_args_list
    assert call.args == (MainMenu.MAIN,)

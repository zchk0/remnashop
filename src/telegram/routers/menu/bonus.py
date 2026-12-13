from html import escape
from typing import Any
from uuid import UUID, uuid4

from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import Notifier
from src.application.common.dao import ReferralDao
from src.application.dto import TelegramUserDto
from src.core.constants import USER_KEY
from src.infrastructure.services.referral_days import ReferralDays
from src.telegram.states import MainMenu


@inject
async def days_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    days: FromDishka[ReferralDays],
    referrals: FromDishka[ReferralDao],
    **kwargs: Any,
) -> dict[str, Any]:
    targets = await days.targets(user.id)
    data = dialog_manager.dialog_data
    return {
        "bonus_days": await referrals.balance(user.id),
        "targets": "\n".join(f"#{s.id} · {escape(s.plan_snapshot.name)}" for s in targets) or "—",
        "days_ready": bool(data.get("day_request")),
        "days_amount": data.get("days_amount", 0),
        "target_id": data.get("target_id", 0),
    }


@inject
async def on_days_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    days: FromDishka[ReferralDays],
    referrals: FromDishka[ReferralDao],
    notifier: FromDishka[Notifier],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    dialog_manager.dialog_data.pop("day_request", None)
    try:
        target, count = map(int, (message.text or "").split())
        if not 1 <= count <= min(3650, await referrals.balance(user.id)) or target not in {
            s.id for s in await days.targets(user.id)
        }:
            raise ValueError
        dialog_manager.dialog_data.update(
            target_id=target, days_amount=count, day_request=str(uuid4())
        )
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
    dialog_manager.show_mode = ShowMode.DELETE_AND_SEND


@inject
async def on_days_confirm(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    days: FromDishka[ReferralDays],
    notifier: FromDishka[Notifier],
) -> None:
    user = dialog_manager.middleware_data[USER_KEY]
    data = dialog_manager.dialog_data
    key = data.pop("day_request", None)
    if not key:
        return
    try:
        completed = await days.redeem(user.id, data["target_id"], data["days_amount"], UUID(key))
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-days-refused")
        return
    except Exception:
        logger.exception("Could not check the bonus days request")
        await notifier.notify_user(user, i18n_key="ntf-days-refused")
        return
    await notifier.notify_user(
        user, i18n_key="ntf-days-complete" if completed else "ntf-days-pending"
    )
    await dialog_manager.switch_to(MainMenu.INVITE)

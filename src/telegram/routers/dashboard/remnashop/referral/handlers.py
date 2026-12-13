from dataclasses import asdict

from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button, Select
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier
from src.application.dto import TelegramUserDto
from src.application.use_cases.settings.commands.referral import (
    ToggleReferralSystem,
    UpdateReferralAccrualStrategy,
    UpdateReferralInvitationReward,
    UpdateReferralLevel,
    UpdateReferralRewardConfig,
    UpdateReferralRewardStrategy,
    UpdateReferralRewardType,
)
from src.core.constants import USER_KEY
from src.core.enums import (
    ReferralAccrualStrategy,
    ReferralRewardStrategy,
    ReferralRewardType,
)
from src.infrastructure.services.referral_links import LinkPreview, ReferralLinks
from src.telegram.states import RemnashopReferral


@inject
async def on_enable_toggle(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    toggle_referral_system: FromDishka[ToggleReferralSystem],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    await toggle_referral_system(user)


@inject
async def on_level_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_level: int,
    update_referral_level: FromDishka[UpdateReferralLevel],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    await update_referral_level(user, selected_level)
    await dialog_manager.switch_to(state=RemnashopReferral.MAIN)


@inject
async def on_reward_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_reward: ReferralRewardType,
    update_reward_type: FromDishka[UpdateReferralRewardType],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    await update_reward_type(user, selected_reward)
    await dialog_manager.switch_to(state=RemnashopReferral.MAIN)


@inject
async def on_accrual_strategy_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_strategy: ReferralAccrualStrategy,
    update_strategy: FromDishka[UpdateReferralAccrualStrategy],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    await update_strategy(user, selected_strategy)
    await dialog_manager.switch_to(state=RemnashopReferral.MAIN)


@inject
async def on_reward_strategy_select(
    callback: CallbackQuery,
    widget: Select,
    dialog_manager: DialogManager,
    selected_strategy: ReferralRewardStrategy,
    update_reward_strategy: FromDishka[UpdateReferralRewardStrategy],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    await update_reward_strategy(user, selected_strategy)
    await dialog_manager.switch_to(state=RemnashopReferral.MAIN)


@inject
async def on_reward_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    notifier: FromDishka[Notifier],
    update_reward_config: FromDishka[UpdateReferralRewardConfig],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]

    if not message.text:
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")
        return

    try:
        await update_reward_config(user, message.text)
    except (ValueError, KeyError, IndexError):
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")


@inject
async def on_invitation_reward_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    notifier: FromDishka[Notifier],
    update_invitation_reward: FromDishka[UpdateReferralInvitationReward],
) -> None:
    dialog_manager.show_mode = ShowMode.EDIT
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    try:
        await update_invitation_reward(user, message.text or "")
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-common.invalid-value")


@inject
async def on_link_input(
    message: Message,
    widget: MessageInput,
    dialog_manager: DialogManager,
    links: FromDishka[ReferralLinks],
    notifier: FromDishka[Notifier],
) -> None:
    actor = dialog_manager.middleware_data[USER_KEY]
    dialog_manager.dialog_data.pop("link_preview", None)
    command = (message.text or "").strip().lower()
    try:
        if command.startswith(("days ", "block ")):
            await links.configure(actor, command)
        else:
            child, parent = map(int, command.split())
            dialog_manager.dialog_data["link_preview"] = asdict(
                await links.preview(actor, child, parent)
            )
    except ValueError:
        await notifier.notify_user(actor, i18n_key="ntf-common.invalid-value")
    dialog_manager.show_mode = ShowMode.DELETE_AND_SEND


@inject
async def on_link_confirmed(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    links: FromDishka[ReferralLinks],
    notifier: FromDishka[Notifier],
) -> None:
    actor = dialog_manager.middleware_data[USER_KEY]
    preview = dialog_manager.dialog_data.pop("link_preview", None)
    if preview:
        try:
            await links.apply(actor, LinkPreview(**preview))
            await notifier.notify_user(actor, i18n_key="ntf-link-saved")
        except ValueError:
            await notifier.notify_user(actor, i18n_key="ntf-link-changed")

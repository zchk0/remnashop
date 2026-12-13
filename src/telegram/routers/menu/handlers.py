from adaptix import Retort
from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove
from aiogram_dialog import DialogManager, ShowMode, StartMode
from aiogram_dialog.widgets.kbd import Button, Select
from dishka import FromDishka
from dishka.integrations.aiogram import inject as inject_message
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import BotService, Notifier, Redirect, TranslatorHub, TranslatorRunner
from src.application.common.dao import SettingsDao, SubscriptionDao
from src.application.dto import (
    MediaDescriptorDto,
    MessagePayloadDto,
    PlanSnapshotDto,
    TelegramUserDto,
)
from src.application.services.trial_captcha import TrialCaptcha
from src.application.use_cases.misc.queries.menu import GetMenuData
from src.application.use_cases.referral.queries.code import GenerateReferralQr
from src.application.use_cases.remnawave.commands.management import (
    DeleteUserAllDevices,
    DeleteUserDevice,
    DeleteUserDeviceDto,
    ReissueSubscription,
)
from src.application.use_cases.subscription.commands.purchase import (
    ActivateTrialSubscription,
    ActivateTrialSubscriptionDto,
)
from src.application.use_cases.user.commands.language import SetUserLanguage
from src.application.use_cases.user.commands.profile_edit import ResetOwnReferralCode
from src.application.use_cases.user.queries.plans import GetAvailablePlanByCode, GetAvailableTrial
from src.core.config import AppConfig
from src.core.constants import USER_KEY
from src.core.enums import Locale, MediaType
from src.core.exceptions import CooldownError
from src.core.utils.i18n_helpers import i18n_format_expire_time
from src.core.utils.i18n_keys import UtilKey
from src.telegram.keyboards import CALLBACK_CHANNEL_CONFIRM, CALLBACK_RULES_ACCEPT
from src.telegram.states import MainMenu, Subscription
from src.telegram.utils import is_double_click

router = Router(name=__name__)


@inject
async def on_language_selected(
    callback: CallbackQuery,
    widget: Select[str],
    dialog_manager: DialogManager,
    item_id: str,
    config: FromDishka[AppConfig],
    set_user_language: FromDishka[SetUserLanguage],
    translator_hub: FromDishka[TranslatorHub],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    if item_id not in config.locales:
        i18n = translator_hub.get_translator_by_locale(user.language)
        await callback.answer(i18n.get("ntf-language-unavailable"), show_alert=True)
        return

    updated_user = await set_user_language(user, Locale(item_id))
    dialog_manager.middleware_data[USER_KEY] = TelegramUserDto.from_user(updated_user)
    await callback.answer()


async def on_start_dialog(user: TelegramUserDto, dialog_manager: DialogManager) -> None:
    logger.info(f"{user.log} Started dialog")
    await dialog_manager.start(
        state=MainMenu.MAIN,
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


@router.message(CommandStart(ignore_case=True))
@inject_message
async def on_start_command(
    message: Message,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
    config: FromDishka[AppConfig],
    i18n: FromDishka[TranslatorRunner],
) -> None:
    if config.bot.remove_reply_keyboard:
        try:
            await message.answer(i18n.get("msg-start-welcome"), reply_markup=ReplyKeyboardRemove())
        except TelegramAPIError:
            logger.warning(f"{user.log} Could not remove the reply keyboard")
    await on_start_dialog(user, dialog_manager)


@router.callback_query(F.data == CALLBACK_RULES_ACCEPT)
async def on_rules_accept(
    callback: CallbackQuery,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
) -> None:
    await on_start_dialog(user, dialog_manager)


@router.callback_query(F.data == CALLBACK_CHANNEL_CONFIRM)
async def on_channel_confirm(
    callback: CallbackQuery,
    user: TelegramUserDto,
    dialog_manager: DialogManager,
) -> None:
    await on_start_dialog(user, dialog_manager)


@inject
async def on_get_trial(
    callback: CallbackQuery,
    widget: Button | Select,
    dialog_manager: DialogManager,
    notifier: FromDishka[Notifier],
    redirect: FromDishka[Redirect],
    retort: FromDishka[Retort],
    get_available_trial: FromDishka[GetAvailableTrial],
    by_code: FromDishka[GetAvailablePlanByCode],
    activate_trial_subscription: FromDishka[ActivateTrialSubscription],
    captcha: FromDishka[TrialCaptcha],
    settings_dao: FromDishka[SettingsDao],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    code = dialog_manager.dialog_data.pop("trial_code", None)
    plan = await by_code(user, code) if code else await get_available_trial.system(user)

    if not plan or not plan.is_trial or not plan.durations:
        await notifier.notify_user(user=user, i18n_key="ntf-common.trial-unavailable")
        return

    settings = await settings_dao.get()
    currency = settings.default_currency
    raw_price = 0 if plan.durations[0].free else plan.durations[0].get_price(currency)

    if raw_price == 0:
        if await captcha.required(user.id, settings.extra.trial_captcha_mode):
            if code:
                await dialog_manager.start(MainMenu.CAPTCHA, data={"trial_code": code})
            else:
                await dialog_manager.switch_to(MainMenu.CAPTCHA)
            return
        trial = PlanSnapshotDto.from_plan(plan, plan.durations[0].days)

        try:
            await activate_trial_subscription.system(ActivateTrialSubscriptionDto(user, trial))
        except Exception:
            logger.exception(f"{user.log} Trial activation failed")
            if user.telegram_id is not None:
                await redirect.to_failed_payment(user.telegram_id)
            return

        if user.telegram_id is not None:
            await redirect.to_success_trial(user.telegram_id)
        return

    await dialog_manager.start(
        state=Subscription.MAIN,
        data={
            "trial_plan": retort.dump(plan),
            "trial_duration": plan.durations[0].days,
        },
    )


async def on_device_open(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
) -> None:
    selected_index = int(dialog_manager.item_id)  # type: ignore[attr-defined]
    hwid_map = dialog_manager.dialog_data.get("hwid_map", [])
    device = hwid_map[selected_index] if 0 <= selected_index < len(hwid_map) else None

    if not device:
        raise ValueError(f"Device not found at index '{selected_index}'")

    dialog_manager.dialog_data["selected_device"] = device
    dialog_manager.dialog_data["selected_hwid"] = device["hwid"]
    dialog_manager.dialog_data["selected_device_model"] = device["device_model"] or ""
    dialog_manager.dialog_data["selected_platform"] = device["platform"] or ""
    dialog_manager.dialog_data["selected_platform_icon"] = device["platform_icon"]
    dialog_manager.dialog_data["selected_created_at"] = device["created_at"]
    await dialog_manager.switch_to(state=MainMenu.DEVICE_DETAILS)


@inject
async def on_device_delete_confirm(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    delete_user_device: FromDishka[DeleteUserDevice],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    full_hwid = dialog_manager.dialog_data.get("selected_hwid")

    if not full_hwid:
        raise ValueError("Missing selected device data")

    try:
        await delete_user_device(user, DeleteUserDeviceDto(user_id=user.id, hwid=full_hwid))
    except CooldownError as e:
        await notifier.notify_user(
            user=user,
            payload=MessagePayloadDto(
                i18n_key="ntf-common.cooldown-active",
                i18n_kwargs={"available_at": i18n_format_expire_time(e.available_at)},
            ),
        )
        return
    await notifier.notify_user(user=user, i18n_key="ntf-devices.deleted")
    await dialog_manager.switch_to(state=MainMenu.DEVICES)


@inject
async def on_device_delete_all_confirm(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    delete_user_all_devices: FromDishka[DeleteUserAllDevices],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    try:
        await delete_user_all_devices(user)
    except CooldownError as e:
        await notifier.notify_user(
            user=user,
            payload=MessagePayloadDto(
                i18n_key="ntf-common.cooldown-active",
                i18n_kwargs={"available_at": i18n_format_expire_time(e.available_at)},
            ),
        )
        return
    await notifier.notify_user(user=user, i18n_key="ntf-devices.all-deleted")
    await dialog_manager.switch_to(state=MainMenu.DEVICES)


@inject
async def on_reissue_subscription_confirm(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    reissue_subscription: FromDishka[ReissueSubscription],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    try:
        await reissue_subscription(user)
    except CooldownError as e:
        await notifier.notify_user(
            user=user,
            payload=MessagePayloadDto(
                i18n_key="ntf-common.cooldown-active",
                i18n_kwargs={"available_at": i18n_format_expire_time(e.available_at)},
            ),
        )
        return
    await notifier.notify_user(user=user, i18n_key="ntf-devices.reissued")
    await dialog_manager.switch_to(state=MainMenu.MAIN)


@inject
async def show_reason(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    i18n: FromDishka[TranslatorRunner],
    subscription_dao: FromDishka[SubscriptionDao],
    get_menu_data: FromDishka[GetMenuData],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    subscription = await subscription_dao.get_current(user.id)

    if subscription:
        reset_at = await get_menu_data.get_traffic_reset_at(subscription)
        kwargs = {
            "status": subscription.current_status,
            "is_trial": subscription.is_trial,
            "traffic_strategy": subscription.traffic_limit_strategy,
            "reset_time": i18n_format_expire_time(reset_at)
            if reset_at is not None
            else [(UtilKey.UNKNOWN, {})],
        }
    else:
        kwargs = {"status": False}

    await callback.answer(
        text=i18n.get("ntf-common.connect-not-available", **kwargs),
        show_alert=True,
    )


@inject
async def on_show_qr(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    bot_service: FromDishka[BotService],
    generate_referral_qr: FromDishka[GenerateReferralQr],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]

    referral_url = await bot_service.get_referral_url(user.referral_code)
    referral_qr = await generate_referral_qr.system(referral_url)

    await notifier.notify_user(
        user=user,
        payload=MessagePayloadDto(
            i18n_key="",
            media=MediaDescriptorDto(kind="bytes", value=referral_qr, filename="qr.png"),
            media_type=MediaType.PHOTO,
            disable_default_markup=False,
            delete_after=None,
        ),
    )


@inject
async def on_text_button_click(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    button_index = int(dialog_manager.item_id)  # type: ignore[attr-defined]
    settings = await settings_dao.get()
    button = next((b for b in settings.menu.buttons if b.index == button_index), None)

    if not button or not (button.payload or button.media_file_id):
        return

    await notifier.notify_user(
        user=user,
        payload=MessagePayloadDto(
            i18n_key="raw-message",
            i18n_kwargs={"content": button.payload},
            media=MediaDescriptorDto(kind="file_id", value=button.media_file_id)
            if button.media_file_id
            else None,
            media_type=button.media_type,
            disable_default_markup=False,
            delete_after=None,
        ),
    )


@inject
async def on_invite(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
) -> None:
    settings = await settings_dao.get()
    if settings.referral.enable:
        await dialog_manager.switch_to(state=MainMenu.INVITE)
    return


@inject
async def on_reset_referral_code(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    reset_own_referral_code: FromDishka[ResetOwnReferralCode],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = dialog_manager.middleware_data[USER_KEY]
    if not is_double_click(dialog_manager, key="reset_referral_code", cooldown=10):
        await notifier.notify_user(user=user, i18n_key="ntf-invite-confirm-reset")
        return
    dialog_manager.dialog_data.pop("reset_referral_code", None)
    try:
        await reset_own_referral_code(user)
    except ValueError:
        await notifier.notify_user(user=user, i18n_key="ntf-common.invalid-value")
        return
    except CooldownError as e:
        await notifier.notify_user(
            user=user,
            payload=MessagePayloadDto(
                i18n_key="ntf-common.cooldown-active",
                i18n_kwargs={"available_at": i18n_format_expire_time(e.available_at)},
            ),
        )
        return
    await notifier.notify_user(user=user, i18n_key="ntf-invite.referral-reset")

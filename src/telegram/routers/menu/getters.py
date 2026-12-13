from decimal import Decimal
from html import escape
from typing import Any

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger

from src.application.common import BotService, Remnawave, TranslatorHub, TranslatorRunner
from src.application.common.dao import ReferralDao, SettingsDao, SubscriptionDao
from src.application.dto import TelegramUserDto
from src.application.services.advertising import cabinet_url
from src.application.use_cases.earning.rewards import GetEarningTasks
from src.application.use_cases.misc.queries.menu import GetMenuData
from src.core.config import AppConfig
from src.core.constants import TIMEZONE
from src.core.enums import ReferralRewardStrategy
from src.core.exceptions import MenuRenderError
from src.core.utils.i18n_helpers import (
    i18n_format_device_limit,
    i18n_format_expire_time,
    i18n_format_traffic_limit,
)
from src.core.utils.i18n_keys import UtilKey
from src.core.utils.panel_identity import subscription_ref
from src.telegram.utils import telegram_local_time


@inject
async def language_getter(
    user: TelegramUserDto,
    config: AppConfig,
    translator_hub: FromDishka[TranslatorHub],
    **kwargs: Any,
) -> dict[str, Any]:
    # Resolve the locale here so a selection is reflected in this same callback,
    # even if another middleware already resolved the request-scoped translator.
    i18n = translator_hub.get_translator_by_locale(user.language)
    languages = []
    for locale in dict.fromkeys(config.locales):
        native_i18n = translator_hub.get_translator_by_locale(locale)
        name = native_i18n.get("language", language=locale)
        languages.append(
            {"locale": locale.value, "label": f"{'✅ ' if locale == user.language else ''}{name}"}
        )
    return {
        "language_prompt": i18n.get("msg-language-select"),
        "language_back": i18n.get("btn-back.menu"),
        "languages": languages,
    }


@inject
async def menu_getter(
    dialog_manager: DialogManager,
    config: AppConfig,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    get_menu_data: FromDishka[GetMenuData],
    subscription_dao: FromDishka[SubscriptionDao],
    settings_dao: FromDishka[SettingsDao],
    get_earning_tasks: FromDishka[GetEarningTasks],
    **kwargs: Any,
) -> dict[str, Any]:
    try:
        menu_data = await get_menu_data(user)
        settings = await settings_dao.get()
        earning_available = (
            bool((await get_earning_tasks(user)).tasks)
            if (settings.earning.allows(user))
            else False
        )
        support_url = bot_service.get_support_url(
            text=i18n.get("message.help", telegram_id=user.telegram_id)
        )

        purchase_discount = user.purchase_discount or 0
        personal_discount = user.personal_discount or 0
        show_purchase_discount = purchase_discount > 0 and purchase_discount >= personal_discount
        show_personal_discount = personal_discount > 0 and not show_purchase_discount

        data: dict[str, Any] = {
            # user
            "telegram_id": user.telegram_id,
            "email": user.email,
            "name": user.name,
            "personal_discount": personal_discount,
            "show_personal_discount": show_personal_discount,
            "purchase_discount": purchase_discount,
            "show_purchase_discount": show_purchase_discount,
            # ui / config
            "has_additional": bool(await subscription_dao.get_additional(user.id)),
            "is_mini_app": config.bot.is_mini_app,
            "is_mini_app_reserve": config.bot.is_mini_app and settings.extra.mini_app_reserve,
            "support_url": support_url,
            "earning_available": earning_available,
            "earning_text": settings.earning.button_text,
            "earning_color": settings.earning.button_color,
            "web_enabled": config.web_enabled,
            "web_cabinet_url": config.web_cabinet_url.strip(),
            # referral
            "referral_enabled": menu_data.is_referral_enabled,
            # defaults
            "has_subscription": False,
            "connectable": False,
            "trial_available": False,
            "trial_is_free": True,
            "trial_price": "",
            "has_device_limit": False,
            "is_trial": False,
            # subscription-related (nullable)
            "status": None,
            "subscription_type": None,
            "traffic_limit": None,
            "device_limit": None,
            "expire_time": None,
            "reset_time": None,
            "next_reset_at": 0,
            "connection_url": None,
            "subscription_url": None,
            "has_subscription_url": False,
            "row_1_buttons": [b for b in menu_data.custom_buttons if b.index in (1, 2)],
            "row_2_buttons": [b for b in menu_data.custom_buttons if b.index in (3, 4)],
            "row_3_buttons": [b for b in menu_data.custom_buttons if b.index in (5, 6)],
        }

        if not menu_data.current_subscription:
            logger.debug(f"{user.log} has no active subscription")
            trial_plan = menu_data.available_trial
            trial_is_free = True
            trial_price_str = ""
            if trial_plan and menu_data.is_trial_available:
                currency = settings.default_currency
                raw_price = (
                    Decimal(0)
                    if trial_plan.durations[0].free
                    else trial_plan.durations[0].get_price(currency)
                )
                trial_is_free = raw_price == 0
                trial_price_str = (
                    f"{raw_price.normalize():f} {currency.symbol}" if not trial_is_free else ""
                )
            data["trial_available"] = menu_data.is_trial_available and menu_data.available_trial
            data["trial_is_free"] = trial_is_free
            data["trial_price"] = trial_price_str
            return data

        subscription = menu_data.current_subscription

        data.update(
            {
                "has_subscription": True,
                "is_trial": subscription.is_trial,
                "traffic_strategy": subscription.traffic_limit_strategy,
                "status": subscription.current_status,
                "subscription_type": subscription.limit_type,
                "traffic_limit": i18n_format_traffic_limit(subscription.traffic_limit),
                "device_limit": i18n_format_device_limit(subscription.device_limit),
                "expire_time": i18n_format_expire_time(subscription.access_until),
                "reset_time": i18n_format_expire_time(menu_data.traffic_reset_at)
                if menu_data.traffic_reset_at is not None
                else [(UtilKey.UNKNOWN, {})],
                "next_reset_at": menu_data.traffic_reset_at.astimezone(TIMEZONE).strftime(
                    "%d.%m.%Y"
                )
                if menu_data.traffic_reset_at is not None
                else 0,
                "connectable": subscription.is_active,
                "has_device_limit": (
                    subscription.has_devices_limit or subscription.device_limit == 0
                )
                if subscription.is_active
                else False,
                "subscription_url": subscription.url,
                "has_subscription_url": bool(subscription.url),
                "connection_url": config.bot.mini_app_url
                if isinstance(config.bot.mini_app_url, str)
                else subscription.url,
            }
        )
        logger.debug(f"Menu data for user {user.log}: {data}")
        return data

    except Exception as e:
        raise MenuRenderError(str(e)) from e


def get_platform_icon(i18n: TranslatorRunner, platform: str | None) -> str:
    known_platforms = {"ios", "android", "windows", "macos", "linux"}

    if platform and platform.lower() in known_platforms:
        return i18n.get(f"platform-icon.{platform.lower()}")
    return i18n.get("platform-icon.default")


@inject
async def devices_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    i18n: FromDishka[TranslatorRunner],
    subscription_dao: FromDishka[SubscriptionDao],
    remnawave: FromDishka[Remnawave],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    current_subscription = await subscription_dao.get_current(user.id)

    if not current_subscription:
        raise ValueError(f"Current subscription for user '{user.telegram_id}' not found")

    devices = await remnawave.get_devices(subscription_ref(current_subscription))

    names = await subscription_dao.get_device_names(current_subscription.id)
    formatted_devices = []
    for index, device in enumerate(devices):
        platform_icon = get_platform_icon(i18n, device.platform)
        name = names.get(device.hwid)
        created_at = device.created_at.strftime("%d.%m.%Y")
        label = (
            f"{platform_icon} {name}"
            if name
            else i18n.get(
                "btn-devices.item",
                platform_icon=platform_icon,
                platform=device.platform or False,
                device_model=device.device_model or False,
                created_at=created_at,
            )
        )
        formatted_devices.append(
            {
                "index": index,
                "hwid": device.hwid,
                "platform": device.platform or "",
                "device_model": device.device_model or "",
                "platform_icon": platform_icon,
                "created_at": created_at,
                "connected_at_local": telegram_local_time(device.created_at),
                "last_fetched_at_local": telegram_local_time(getattr(device, "updated_at", None)),
                "name": name,
                "label": label,
                "subscription_id": current_subscription.id,
            }
        )

    dialog_manager.dialog_data["hwid_map"] = formatted_devices

    settings = await settings_dao.get()

    return {
        "current_count": len(devices),
        "max_count": current_subscription.device_limit,
        "devices": formatted_devices,
        "devices_empty": len(devices) == 0,
        "has_devices": len(devices) > 0,
        "device_single_enabled": int(settings.extra.device_single_reset.enabled),
        "device_all_enabled": int(settings.extra.device_all_reset.enabled),
        "link_reset_enabled": int(settings.extra.link_reset.enabled),
    }


@inject
async def device_details_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    device = dialog_manager.dialog_data["selected_device"]
    title = device["name"] or device["device_model"] or device["platform"] or "HWID"
    settings = await settings_dao.get()
    return {
        "device_title": escape(title),
        "connected_at_local": device["connected_at_local"] or "\u2014",
        "last_fetched_at_local": device["last_fetched_at_local"] or "\u2014",
        "has_custom_name": bool(device["name"]),
        "can_delete": settings.extra.device_single_reset.enabled,
    }


@inject
async def device_confirm_delete_getter(
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    **kwargs: Any,
) -> dict[str, Any]:
    return {
        "device_model": escape(dialog_manager.dialog_data.get("selected_device_model", "")),
        "platform": escape(dialog_manager.dialog_data.get("selected_platform", "")),
        "platform_icon": dialog_manager.dialog_data.get("selected_platform_icon", ""),
        "created_at": dialog_manager.dialog_data.get("selected_created_at", ""),
    }


@inject
async def invite_getter(
    config: AppConfig,
    dialog_manager: DialogManager,
    user: TelegramUserDto,
    bot_service: FromDishka[BotService],
    i18n: FromDishka[TranslatorRunner],
    settings_dao: FromDishka[SettingsDao],
    referral_dao: FromDishka[ReferralDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    referrals = await referral_dao.get_referrals_count(user.id)
    payments = await referral_dao.get_referrals_with_payment_count(user.id)
    referral_url = await bot_service.get_referral_url(user.referral_code)
    support_url = ""
    if user.points > 0 and (config.bot.support_url or config.bot.support_username):
        support_url = bot_service.get_support_url(
            text=i18n.get("message.withdraw-points", telegram_id=user.telegram_id)
        )
    web = (
        cabinet_url(config, "ref", user.referral_code)
        if settings.access.can_register(invited=True)
        else ""
    )
    return {
        "reward_type": settings.referral.reward.type,
        "referrals": referrals,
        "bonus_days": await referral_dao.balance(user.id),
        "bank_days": settings.referral.bank_days,
        "payments": payments,
        "points": user.points,
        "ref_bot": settings.menu.referral_bot_position,
        "ref_web": settings.menu.referral_web_position,
        "cabinet_referral_url": web if len(web) <= 256 else "",
        "referral_url": referral_url,
        "withdraw": support_url,
        "referral_reset_enabled": int(settings.extra.referral_reset.enabled),
    }


@inject
async def invite_about_getter(
    dialog_manager: DialogManager,
    i18n: FromDishka[TranslatorRunner],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    reward_config = settings.referral.reward.config

    max_level = settings.referral.level.value
    identical_reward = settings.referral.reward.is_identical

    reward_levels: dict[str, str] = {}
    for lvl, val in reward_config.items():
        if lvl.value <= max_level:
            reward_levels[f"reward_level_{lvl.value}"] = i18n.get(
                "msg-invite-reward",
                value=val,
                reward_strategy_type=settings.referral.reward.strategy,
                reward_type=settings.referral.reward.type,
            )

    return {
        **reward_levels,
        "bank_days": int(settings.referral.bank_days),
        "reward_type": settings.referral.reward.type,
        "reward_strategy_type": settings.referral.reward.strategy,
        "accrual_strategy": settings.referral.accrual_strategy,
        "invitation_enabled": settings.referral.accrual_strategy.rewards_invitation,
        "payment_rewards_enabled": settings.referral.accrual_strategy.rewards_payments,
        "invitation_reward": i18n.get(
            "msg-invite-reward",
            value=settings.referral.invitation_reward,
            reward_type=settings.referral.reward.type,
            reward_strategy_type=ReferralRewardStrategy.AMOUNT,
        ),
        "identical_reward": identical_reward,
        "max_level": max_level,
    }

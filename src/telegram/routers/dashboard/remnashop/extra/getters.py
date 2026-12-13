from typing import Any

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common.dao import SettingsDao


@inject
async def extra_getter(
    dialog_manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    settings = await settings_dao.get()
    extra = settings.extra
    book = extra.price_book
    return {
        "price_anchor": book.anchor.value,
        "price_zone": settings.notifications.shop_timezone,
        "price_credit": "traffic" if book.traffic_cap else "on" if book.credit else "off",
        "price_rates": ", ".join(f"{c.value}={r.value}" for c, r in book.rates.items()) or "—",
        "price_sales": ", ".join(
            f"#{k} −{v.percent}% ×{v.limit or '∞'}" for k, v in book.sales.items()
        )[:250]
        or "—",
        "price_tiers": ", ".join(f"{v} → {p}%" for v, p in book.tiers)[:160] or "—",
        "price_addons": ", ".join(book.addons)[:160] or "—",
        "device_single_enabled": extra.device_single_reset.enabled,
        "device_single_cooldown": extra.device_single_reset.cooldown_hours,
        "device_all_enabled": extra.device_all_reset.enabled,
        "device_all_cooldown": extra.device_all_reset.cooldown_hours,
        "link_reset_enabled": extra.link_reset.enabled,
        "link_reset_cooldown": extra.link_reset.cooldown_hours,
        "referral_reset_enabled": extra.referral_reset.enabled,
        "referral_reset_cooldown": extra.referral_reset.cooldown_hours,
        "trial_captcha_mode": extra.trial_captcha_mode,
        "max_subscriptions": extra.max_subscriptions,
        "grace_enabled": extra.grace_enabled,
        "expiry_disable_enabled": extra.expiry_disable_enabled,
        "grace_days": extra.grace_days,
        "grace_traffic_mb": extra.grace_traffic_mb,
        "grace_squads": ", ".join(extra.grace_squads) or "—",
        "grace_external": extra.grace_external or "—",
        "grace_tag": extra.grace_tag or "—",
        "grace_strategy": extra.grace_strategy,
        "after_days": extra.expiry_disable_after_days,
        "warn_days": extra.expiry_disable_warn_days,
        "revoke_leave": extra.revoke_trial_on_channel_leave,
        "revoke_block": extra.revoke_trial_on_bot_block,
        "trial_channel_guard_enabled": extra.trial_channel_guard,
        "mini_app_reserve_enabled": extra.mini_app_reserve,
    }

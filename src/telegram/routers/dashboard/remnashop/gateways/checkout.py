from html import escape
from typing import Any

from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button, Select
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import Notifier, TranslatorRunner
from src.application.common.dao import PaymentGatewayDao, SettingsDao
from src.application.dto import TelegramUserDto
from src.application.dto.settings import RecommendedPaymentDto
from src.application.services.checkout import checkout_methods
from src.application.use_cases.gateways.commands.checkout_settings import (
    SetGatewayMarkups,
    SetGatewayMarkupsDto,
    SetPaymentMarkupsEnabled,
    SetRecommendedPayment,
)
from src.core.constants import USER_KEY
from src.core.enums import PaymentGatewayType
from src.telegram.states import RemnashopGateways


@inject
async def recommendation_getter(
    gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    i18n: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    recommendation = (await settings_dao.get_fresh()).extra.recommended_payment
    methods = []
    for gateway in await gateway_dao.get_active():
        if gateway.settings and not gateway.settings.is_configured:
            continue
        gateway_title = i18n.get("gateway-type", gateway_type=gateway.type)
        for method in checkout_methods(gateway):
            method_title = method.title
            if gateway.type == PaymentGatewayType.YOOKASSA and method.id is not None:
                method_title = i18n.get("yookassa-method", method=str(method.id))
            selected = recommendation == RecommendedPaymentDto(
                gateway_type=gateway.type, method_id=method.id
            )
            methods.append(
                {
                    "id": f"{gateway.type.value}:{method.id or ''}",
                    "title": f"{gateway_title} · {method_title}" if method_title else gateway_title,
                    "selected": int(selected),
                }
            )
    return {"recommendation_methods": methods, "has_recommendation": recommendation is not None}


@inject
async def on_recommended_method_select(
    callback: CallbackQuery,
    widget: Select,
    manager: DialogManager,
    selected: str,
    set_recommended: FromDishka[SetRecommendedPayment],
    i18n: FromDishka[TranslatorRunner],
) -> None:
    user: TelegramUserDto = manager.middleware_data[USER_KEY]
    gateway, _, method = selected.partition(":")
    try:
        await set_recommended(
            user,
            RecommendedPaymentDto(
                gateway_type=PaymentGatewayType(gateway), method_id=method or None
            ),
        )
    except ValueError:
        await callback.answer(i18n.get("ntf-gateway-recommendation-unavailable"), show_alert=True)
        return
    await callback.answer()


@inject
async def on_recommendation_clear(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    set_recommended: FromDishka[SetRecommendedPayment],
) -> None:
    await set_recommended(manager.middleware_data[USER_KEY], None)
    await callback.answer()


@inject
async def on_payment_markups_toggle(
    callback: CallbackQuery,
    widget: Button,
    manager: DialogManager,
    settings_dao: FromDishka[SettingsDao],
    set_enabled: FromDishka[SetPaymentMarkupsEnabled],
) -> None:
    settings = await settings_dao.get_fresh()
    await set_enabled(manager.middleware_data[USER_KEY], not settings.extra.payment_markups_enabled)
    await callback.answer()


@inject
async def gateway_markups_getter(
    dialog_manager: DialogManager,
    gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    **kwargs: Any,
) -> dict[str, Any]:
    gateway = await gateway_dao.get_by_id(dialog_manager.dialog_data["gateway_id"])
    if gateway is None:
        raise ValueError("Payment gateway is unavailable")
    extra = (await settings_dao.get_fresh()).extra
    markups = extra.payment_markups.get(gateway.type, {})
    lines = "\n".join(f"{key or 'default'}={value}" for key, value in markups.items())
    return {
        "gateway_type": gateway.type,
        "is_yookassa": int(gateway.type == PaymentGatewayType.YOOKASSA),
        "markups": escape(lines) or "—",
    }


@inject
async def on_gateway_markups_input(
    message: Message,
    widget: MessageInput,
    manager: DialogManager,
    gateway_dao: FromDishka[PaymentGatewayDao],
    set_markups: FromDishka[SetGatewayMarkups],
    notifier: FromDishka[Notifier],
) -> None:
    user: TelegramUserDto = manager.middleware_data[USER_KEY]
    gateway = await gateway_dao.get_by_id(manager.dialog_data["gateway_id"])
    try:
        if gateway is None:
            raise ValueError("Payment gateway is unavailable")
        await set_markups(user, SetGatewayMarkupsDto(gateway.type, message.text or ""))
    except ValueError:
        await notifier.notify_user(user, i18n_key="ntf-gateway-markup-invalid")
        return
    await manager.switch_to(RemnashopGateways.SETTINGS)

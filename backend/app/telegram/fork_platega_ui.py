"""Telegram opt-in and management for provider-managed Platega payments."""

import os
from typing import Any, Optional

import httpx
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.core.constants import USER_KEY
from app.core.enums import PurchaseType
from app.modules.transactions import subscription_interval
from app.modules.users import UserDto
from app.telegram.dialogs.context import selected_subscription_id

router = Router(name=__name__)
TERMS = {
    "ru": {
        "heading": "Автопродление через Platega",
        "select": "Выбери подписку для автопродления через СБП.",
        "empty": "Нет доступных подписок для автопродления.",
        "failed": "Не удалось выполнить действие. Проверь состояние автопродления через /autopay.",
        "accept": "Согласен на автосписания",
        "pay": "Привязать счёт в банке",
        "cancel": "Отключить автопродление",
        "cancel_confirm": "Подтверди отмену будущих списаний через Platega.",
        "status": {
            "ACTIVE": "действует",
            "PENDING": "ждёт привязки",
            "CREATING": "оформляется",
            "UNKNOWN": "нужна сверка с магазином",
            "CANCELING": "отменяется",
            "CANCELED": "будущие списания отключены",
            "PAST_DUE": "платёж просрочен",
            "FAILED": "ошибка",
        },
    },
    "en": {
        "heading": "Platega automatic renewal",
        "select": "Choose the subscription to renew via SBP.",
        "empty": "No eligible subscriptions for automatic renewal.",
        "failed": "The action could not be completed. Check the subscription with /autopay.",
        "accept": "Accept automatic charges",
        "pay": "Authorize in your bank",
        "cancel": "Turn off automatic renewal",
        "cancel_confirm": "Confirm cancellation of future Platega charges.",
        "status": {
            "ACTIVE": "active",
            "PENDING": "awaiting authorization",
            "CREATING": "being set up",
            "UNKNOWN": "merchant confirmation required",
            "CANCELING": "cancellation pending",
            "CANCELED": "future charges disabled",
            "PAST_DUE": "past due",
            "FAILED": "failed",
        },
    },
}


def language(user: UserDto) -> dict[str, Any]:
    return TERMS["ru" if str(user.language).lower() == "ru" else "en"]


def keyboard(rows: list[list[InlineKeyboardButton]]) -> Optional[InlineKeyboardMarkup]:
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def allowed(chat: Any, sender: Any, user: UserDto) -> bool:
    return (
        chat.type == "private"
        and sender is not None
        and not sender.is_bot
        and sender.id == user.telegram_id
    )


async def call(user: UserDto, action: str, **fields: Any) -> Optional[dict]:
    try:
        async with httpx.AsyncClient(timeout=22, trust_env=False) as client:
            response = await client.post(
                "http://api:5000/internal/platega-autopay",
                headers={"Authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]},
                json={"telegram_id": user.telegram_id, "action": action, **fields},
            )
            response.raise_for_status()
            payload = response.json()
            return payload if isinstance(payload, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


def display(row: dict) -> str:
    return str(row["consent_text"])


def checkout_available(plan: Any, data: dict) -> bool:
    if (
        os.environ.get("PILOT_PLATEGA_AUTOPAY") != "1"
        or plan is None
        or plan.is_trial
        or not plan.allow_renewal
    ):
        return False
    try:
        subscription_interval(data["duration_days"])
    except ValueError:
        return False
    return any(m["gateway_type"] == "PLATEGA" and m["currency"] == "RUB" for m in data["methods"])


def checkout_label(user: UserDto) -> str:
    return (
        "Platega · автопродление через СБП"
        if language(user) is TERMS["ru"]
        else "Platega · automatic renewal via SBP"
    )


async def send_offer(message: Message, t: dict[str, Any], result: Optional[dict]) -> None:
    if result is None:
        await message.answer(t["failed"], parse_mode=None)
        return
    markup = keyboard(
        [[InlineKeyboardButton(text=t["accept"], callback_data="pga:accept:" + str(result["id"]))]]
    )
    await message.answer(display(result), reply_markup=markup, parse_mode=None)


async def on_platega_checkout(callback: CallbackQuery, widget: Any, manager: Any) -> None:
    user = manager.middleware_data[USER_KEY]
    message = callback.message
    if not isinstance(message, Message) or not allowed(message.chat, callback.from_user, user):
        return
    data = manager.dialog_data
    purchase_type = data["purchase_type"]
    result = await call(
        user,
        "offer",
        purchase_type=purchase_type,
        plan_id=data["plan_id"],
        days=data["duration_days"],
        plan_code=data.get("plan_code"),
        target=None
        if purchase_type == PurchaseType.NEW.value
        else selected_subscription_id(manager),
    )
    await send_offer(message, language(user), result)


def buttons(t: dict[str, Any], row: dict) -> list[list[InlineKeyboardButton]]:
    result = []
    if row["checkout_url"]:
        result.append([InlineKeyboardButton(text=t["pay"], url=row["checkout_url"])])
    if row["status"] in {"ACTIVE", "PENDING", "PAST_DUE", "CANCELING"}:
        result.append(
            [InlineKeyboardButton(text=t["cancel"], callback_data="pga:stop:" + str(row["id"]))]
        )
    return result


@router.message(Command("autopay"))
async def autopay_menu(message: Message, user: UserDto) -> None:
    if not allowed(message.chat, message.from_user, user):
        return
    t = language(user)
    data = await call(user, "list")
    if data is None:
        await message.answer(t["failed"], parse_mode=None)
        return
    for row in data["mandates"][:10]:
        await message.answer(
            f"{t['heading']}\n{display(row)}\n{t['status'][row['status']]}\nID {row['id']}",
            reply_markup=keyboard(buttons(t, row)),
            parse_mode=None,
        )
    options = [
        [
            InlineKeyboardButton(
                text=f"{row['name'][:43]} · #{row['id']}", callback_data=f"pga:offer:{row['id']}"
            )
        ]
        for row in data["options"][:20]
    ]
    if options or not data["mandates"]:
        await message.answer(
            t["select"] if options else t["empty"], reply_markup=keyboard(options), parse_mode=None
        )


@router.callback_query(F.data.regexp(r"^pga:(offer|accept|stop|cancel):[^:]+$"))
async def autopay_button(callback: CallbackQuery, user: UserDto) -> None:
    message = callback.message
    if not isinstance(message, Message) or not allowed(message.chat, callback.from_user, user):
        await callback.answer()
        return
    _, action, key = (callback.data or "").split(":", 2)
    t = language(user)
    await callback.answer()
    if action == "stop":
        await message.answer(
            t["cancel_confirm"],
            parse_mode=None,
            reply_markup=keyboard(
                [
                    [InlineKeyboardButton(text=t["cancel"], callback_data="pga:cancel:" + key)],
                ]
            ),
        )
        return
    if action == "offer":
        if not key.isascii() or not key.isdigit():
            return
        result = await call(user, action, target=int(key))
        await send_offer(message, t, result)
        return
    result = await call(user, action, key=key)
    if not result:
        await message.answer(t["failed"], parse_mode=None)
        return
    await message.answer(
        t["status"][result["status"]], reply_markup=keyboard(buttons(t, result)), parse_mode=None
    )

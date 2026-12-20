"""Adapt the fork's customer UI to the 1.2.1 Telegram dispatcher."""

import os
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx
from aiogram import Router
from aiogram.enums import ContentType, ParseMode
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, Message, WebAppInfo
from aiogram_dialog import Dialog, DialogManager, ShowMode, StartMode, Window
from aiogram_dialog.api.entities import MediaAttachment
from aiogram_dialog.api.internal import RawKeyboard
from aiogram_dialog.widgets.kbd import Keyboard
from aiogram_dialog.widgets.media import DynamicMedia
from aiogram_dialog.widgets.text import Format
from dishka.integrations.aiogram_dialog import CONTAINER_NAME
from loguru import logger

from app.core.config import AppConfig
from app.core.constants import USER_KEY
from app.modules.settings import GetShopSettingsUseCase
from app.modules.users import UserDto
from app.telegram.dialogs.keyboard import ConfigKeyboard
from app.telegram.dialogs.rendering import banner_within_caption
from app.telegram.states import MainMenu

router = Router(name=__name__)


class ForkPages(StatesGroup):
    PAGE = State()


async def ui(user: UserDto, page: str, **options: Any) -> Optional[dict]:
    if not user or not user.telegram_id or user.is_blocked:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=35 if page == "check" else 7, trust_env=False
        ) as client:
            response = await client.post(
                "http://tobevpn:8010/internal/telegram-ui",
                headers={"Authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]},
                json={"telegram_id": user.telegram_id, "page": page, **options},
            )
            response.raise_for_status()
            payload = response.json()
            return payload if isinstance(payload, dict) else None
    except (httpx.HTTPError, ValueError) as error:
        # Never log the rendered profile or subscription link.
        logger.warning("Fork Telegram page {} unavailable ({})", page, type(error).__name__)
        return None


def support_link(url: str, text: str) -> str:
    if text and url.startswith("https://t.me/") and "?" not in url:
        return url + "?text=" + quote(text, safe="")
    return url


def photo(config: AppConfig, section: str) -> Optional[MediaAttachment]:
    relative = "ru/earning.png" if section == "tasks" else "default.jpg"
    path = Path(config.media_dir) / "fork" / "banners" / relative
    if section == "tasks" and not path.is_file():
        return photo(config, "menu")
    return MediaAttachment(type=ContentType.PHOTO, path=path) if path.is_file() else None


async def decorate(
    data: dict, user: UserDto, config: AppConfig, window: Any, shown: Any, banner: Any
) -> dict[str, Any]:
    # For multiple subscriptions use the upstream selector, never show a different link.
    extra = await ui(
        user,
        "menu",
        trial=bool(data["trial_available"] or data["trial_paid_available"]),
        price=data["trial_price"],
    )
    if not extra:
        return data
    data["fork"] = extra
    if data["single_subscription"] and extra.get("subscription_id") == getattr(shown, "id", None):
        data["menu_text"] = extra["text"]
    if window.banner_name == "default":
        banner = photo(config, "menu") or banner
    data["banner"] = banner_within_caption(banner, data["menu_text"])
    return data


def custom_button(item: dict, action: Any) -> Optional[InlineKeyboardButton]:
    kw = {"text": item["text"], "style": item["style"]}
    payload = item["payload"]
    if not item["text"].strip():
        return None
    if item["kind"] == "TEXT":
        return InlineKeyboardButton(**kw, callback_data=action("text:" + str(item["id"])))
    if item["kind"] == "COPY" and 0 < len(payload) <= 256:
        return InlineKeyboardButton(**kw, copy_text=CopyTextButton(text=payload))
    if item["kind"] == "WEB_APP" and payload.startswith("https://"):
        return InlineKeyboardButton(**kw, web_app=WebAppInfo(url=payload))
    if item["kind"] == "URL" and payload.startswith(("https://", "http://", "tg://")):
        return InlineKeyboardButton(**kw, url=payload)
    return None


class MenuKeyboard(ConfigKeyboard):
    async def _render_keyboard(self, data: dict, manager: Any) -> RawKeyboard:
        extra = data.get("fork")
        if not extra:
            return await super()._render_keyboard(data, manager)
        # Keep upstream callback IDs, visibility, navigation, pricing and permission checks.
        rows = []
        for row in data["buttons"]:
            native = []
            for original in row:
                b = original.copy()
                if b.get("action_key") == "show_connect_problem":
                    b.update(
                        text=extra["labels"]["connect-not-available"],
                        icon=None,
                        icon_custom_emoji_id=None,
                    )
                if data.get("support_url") and b.get("url_value") == data["support_url"]:
                    b["url_value"] = support_link(b["url_value"], extra["support_text"])
                native.append(b)
            rows.append(native)
        keyboard = await super()._render_keyboard({**data, "buttons": rows}, manager)
        for start in (1, 3, 5):
            links = [
                custom_button(item, self._item_callback_data)
                for item in extra["buttons"]
                if start <= item["id"] <= start + 1
            ]
            if buttons := [button for button in links if button]:
                keyboard.append([*buttons])
        if extra.get("earning"):
            keyboard.append(
                [
                    InlineKeyboardButton(
                        text=extra["earning"],
                        style=extra["color"],
                        callback_data=self._item_callback_data("tasks"),
                    )
                ]
            )
        return keyboard

    async def _process_item_callback(
        self, callback: CallbackQuery, item_id: str, dialog: Any, manager: Any
    ) -> bool:
        if item_id == "tasks":
            await manager.start(ForkPages.PAGE, data={"page": "tasks"})
            return True
        if item_id.startswith("text:") and item_id[5:] in "123456" and len(item_id) == 6:
            result = await ui(manager.middleware_data[USER_KEY], "text", item=int(item_id[5:]))
            if result and result["text"] and isinstance(callback.message, Message):
                await callback.message.answer(result["text"], parse_mode=ParseMode.HTML)
            return True
        return await super()._process_item_callback(callback, item_id, dialog, manager)


@router.message(Command("tasks", "language", "rules", "help", "paysupport"))
async def command(message: Message, user: UserDto, dialog_manager: DialogManager) -> None:
    page = (message.text or "/help").split()[0].split("@")[0][1:].lower()
    await dialog_manager.start(
        ForkPages.PAGE,
        data={"page": page},
        mode=StartMode.RESET_STACK,
        show_mode=ShowMode.DELETE_AND_SEND,
    )


async def page_getter(dialog_manager: DialogManager, **kwargs: Any) -> dict:
    manager = dialog_manager
    scope = manager.middleware_data[CONTAINER_NAME]
    user = manager.middleware_data[USER_KEY]
    en = user.language.value == "en"
    start = manager.start_data
    page = manager.dialog_data.get("page") or (start["page"] if isinstance(start, dict) else "help")
    result = await ui(user, page, item=manager.dialog_data.get("item"))
    if not result:
        result = {
            "text": "Temporarily unavailable. Try again."
            if en
            else "Временно недоступно. Попробуйте ещё раз."
        }
    if not result.get("text") and page == "rules":
        result["text"] = "Documents — /terms" if en else "Правовые документы — /terms"
    if result.get("support_text"):
        shop = await (await scope.get(GetShopSettingsUseCase)).system()
        url = (
            f"https://t.me/{shop.support_telegram}"
            if shop.support_telegram
            else shop.support_url or ""
        )
        if url:
            result["contact"] = support_link(url, result["support_text"])
        elif page in ("help", "paysupport"):
            result["text"] = (
                "Support contact is not configured." if en else "Контакт поддержки ещё не настроен."
            )
    banner = None
    if page in ("tasks", "task", "advertise"):
        banner = photo(await scope.get(AppConfig), "tasks" if not en else "menu")
    result["page"] = page
    result["home"] = "← Menu" if en else "← В меню"
    result["banner"] = banner_within_caption(banner, result["text"])
    return result


class PageKeyboard(Keyboard):
    async def _render_keyboard(self, data: dict, manager: Any) -> RawKeyboard:
        rows: RawKeyboard = []

        def action(label: str, key: str) -> None:
            rows.append(
                [InlineKeyboardButton(text=label, callback_data=self._item_callback_data(key))]
            )

        for option in data.get("choices", []):
            action(option["label"], "lang:" + option["locale"])
        tasks = data.get("tasks", [])
        offset = min(manager.dialog_data.get("offset", 0), max(0, (len(tasks) - 1) // 7 * 7))
        for task in tasks[offset : offset + 7]:
            action(task["label"], "task:" + str(task["id"]))
        if offset:
            action("‹", "prev")
        if len(tasks) > offset + 7:
            action("›", "next")
        if data.get("advertise"):
            action(data["advertise"], "advertise")
        if data.get("url"):
            rows.append([InlineKeyboardButton(text=data["open"], url=data["url"])])
            action(data["check"], "check")
        if data.get("contact"):
            rows.append([InlineKeyboardButton(text=data["support"], url=data["contact"])])
        if data["page"] in ("task", "advertise"):
            action(data.get("back", data["home"]), "tasks")
        else:
            action(data["home"], "home")
        return rows

    async def _process_item_callback(
        self, callback: CallbackQuery, item_id: str, dialog: Any, manager: Any
    ) -> bool:
        user = manager.middleware_data[USER_KEY]
        state = manager.dialog_data
        if user.telegram_id != callback.from_user.id or user.is_blocked:
            return False
        if item_id == "home":
            await manager.start(MainMenu.MAIN, mode=StartMode.RESET_STACK)
        elif item_id in ("lang:ru", "lang:en"):
            chosen = item_id[5:]
            if not await ui(user, "language", language=chosen):
                await callback.answer("Language unavailable / Язык недоступен", show_alert=True)
            else:
                manager.middleware_data[USER_KEY] = user.model_copy(
                    update={"language": type(user.language)(chosen)}
                )
        elif item_id in ("tasks", "advertise"):
            state.update(page=item_id, item=None)
        elif item_id in ("next", "prev"):
            state["offset"] = max(0, state.get("offset", 0) + (7 if item_id == "next" else -7))
        elif item_id.startswith("task:") and item_id[5:].isdecimal():
            state.update(page="task", item=int(item_id[5:]))
        elif item_id == "check" and state.get("page") == "task":
            await check_task(callback, user, state)
        else:
            return False
        return True


async def check_task(callback: CallbackQuery, user: UserDto, state: dict) -> None:
    task = await ui(user, "task", item=state["item"])
    channel = (task or {}).get("channel")
    en = user.language.value == "en"
    if not channel or callback.bot is None:
        state.update(page="tasks", item=None)
        return
    try:
        member = await callback.bot.get_chat_member(chat_id=channel, user_id=callback.from_user.id)
    except Exception:
        await callback.answer("Try again later" if en else "Попробуйте позже", show_alert=True)
        return
    verified = channel if member.status in {"member", "creator", "administrator"} else None
    result = await ui(user, "check", item=state["item"], member_channel=verified)
    if result and result["ok"]:
        state.update(page="tasks", item=None)
    await callback.answer(
        result["alert"] if result else ("Try again later" if en else "Попробуйте позже"),
        show_alert=True,
    )


pages = Dialog(
    Window(
        DynamicMedia("banner"),
        Format("{text}"),
        PageKeyboard(id="forkpage"),
        state=ForkPages.PAGE,
        parse_mode=ParseMode.HTML,
        getter=page_getter,
    )
)

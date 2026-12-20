"""Private rendering and task actions for the 1.2.1 Telegram process."""

import asyncio
from copy import copy
from html import escape
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Remnawave, TranslatorHub
from src.application.common.dao import PlanDao, SettingsDao, SubscriptionDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.earning.rewards import (
    ClaimChannelReward,
    EarningError,
    GetEarningTasks,
)
from src.application.use_cases.misc.queries.menu import GetMenuData
from src.application.use_cases.user.queries.plans import GetAvailableTrial
from src.core.config import AppConfig
from src.core.enums import Locale
from src.telegram.routers.earning.getters import earning_getter
from src.telegram.routers.menu.getters import language_getter, menu_getter

from .bridge import require_telegram

router = APIRouter(dependencies=[Depends(require_telegram)])


class Screen(BaseModel):
    telegram_id: int = Field(gt=0)
    page: Literal[
        "menu",
        "tasks",
        "task",
        "advertise",
        "check",
        "language",
        "help",
        "paysupport",
        "rules",
        "text",
    ]
    item: int | None = Field(default=None, gt=0)
    language: Literal["ru", "en"] | None = None
    member_channel: int | None = None
    trial: bool = False
    price: str = ""


class ResetLookup:
    """Let the original reset calculator use the stored anchor if the panel is slow."""

    def __init__(self, panel, config):
        self.panel = panel
        self.offline = config.remnawave.token.get_secret_value() in {
            "unused",
            "pilot-pending-setup",
        }

    async def get_user_by_uuid(self, reference):
        if self.offline:
            return None
        try:
            return await asyncio.wait_for(self.panel.get_user_by_uuid(reference), timeout=1.5)
        except TimeoutError:
            return None


class LocalLinks:
    """The upstream bot owns referral URLs and support links. Never query getMe here."""

    async def get_referral_url(self, code: str) -> str:
        return ""

    def get_support_url(self, text: str) -> str:
        return text


class Membership:
    def __init__(self, request: Screen):
        self.request = request

    async def get_chat_member(self, channel: int, user: int):
        # The authenticated bot checks membership itself, never trust callback data.
        if self.request.member_channel != channel or user != self.request.telegram_id:
            raise EarningError("ntf-earning.not-subscribed")
        return SimpleNamespace(status="member")


async def language_page(scope, user, hub, config, screen):
    db = await scope.get(AsyncSession)
    active = set(await db.scalars(text("SELECT lower(locale::text) FROM public.active_locales")))
    options = await language_getter.__dishka_orig_func__(user, config, hub)
    available = [row for row in options["languages"] if row["locale"] in active]
    if screen.language:
        if screen.language not in {row["locale"] for row in available}:
            raise HTTPException(422)
        await db.execute(
            text("""UPDATE tobevpn.users SET language=CAST(:locale AS tobevpn.locale),
            is_language_manual=true WHERE id=:uid"""),
            {"locale": screen.language.upper(), "uid": user.id},
        )
        await (await scope.get(UnitOfWork)).commit()
        user.language = Locale(screen.language)
        options = await language_getter.__dishka_orig_func__(user, config, hub)
    return {
        "text": options["language_prompt"],
        "back": options["language_back"],
        "choices": [row for row in options["languages"] if row["locale"] in active],
    }


async def profile(scope, user, i18n, settings, config, screen):
    subs = await scope.get(SubscriptionDao)
    links = LocalLinks()
    query = GetMenuData(
        await scope.get(PlanDao),
        settings,
        subs,
        links,
        i18n,
        await scope.get(GetAvailableTrial),
        ResetLookup(await scope.get(Remnawave), config),
    )
    menu = await query(user)

    async def cached_menu(_user):
        return menu

    data = await menu_getter.__dishka_orig_func__(
        None,
        config,
        user,
        links,
        i18n,
        cached_menu,
        subs,
        settings,
        await scope.get(GetEarningTasks),
    )
    # Eligibility and current checkout price remain under the control of 1.2.1.
    data.update(
        name=escape(user.name),
        trial_available=screen.trial,
        trial_price=screen.price,
        subscription_url=escape(data["subscription_url"] or ""),
    )
    buttons = [
        {
            "id": b.index,
            "text": b.text,
            "kind": b.type.value,
            "style": b.color,
            "payload": b.payload if b.type.value != "TEXT" else "",
        }
        for row in (1, 2, 3)
        for b in data.pop(f"row_{row}_buttons")
    ]
    if screen.page == "text":
        valid = {button["id"] for button in buttons if button["kind"] == "TEXT"}
        if screen.item not in valid:
            raise HTTPException(404)
        button = next(b for b in (await settings.get()).menu.buttons if b.index == screen.item)
        return {"text": button.payload}
    labels = {"connect-not-available": i18n.get("btn-menu.connect-not-available", **data)}
    return {
        "text": i18n.get("msg-main-menu", **data),
        "buttons": buttons,
        "labels": labels,
        "earning": data["earning_text"]
        if data["earning_available"] and data["has_subscription"]
        else None,
        "color": data["earning_color"],
        "support_text": data["support_url"],
        "subscription_id": getattr(menu.current_subscription, "id", None),
    }


async def tasks(scope, user, i18n, settings, screen):
    query = await scope.get(GetEarningTasks)
    if screen.page == "check":
        if not screen.item:
            raise HTTPException(422)
        # Keep the original locks, claim snapshot, capacity check and retry semantics.
        claim = copy(await scope.get(ClaimChannelReward))
        claim.bot_service = Membership(screen)
        try:
            await claim(user, screen.item)
        except EarningError as error:
            return {"alert": i18n.get(str(error)), "ok": False}
        return {"alert": i18n.get("ntf-earning.success"), "ok": True}

    data = await earning_getter.__dishka_orig_func__(
        SimpleNamespace(dialog_data={"task_id": screen.item}),
        user,
        query,
        settings,
        LocalLinks(),
        i18n,
    )
    result = {"back": i18n.get("btn-back.general"), "support": i18n.get("btn-menu.support")}
    if screen.page == "task" and data["task_available"]:
        task = next(t for t in (await query(user)).tasks if t.id == screen.item)
        return dict(
            result,
            text=i18n.get("msg-earning-task", **data),
            url=data["channel_url"],
            channel=task.channel_id,
            open=i18n.get("btn-earning.open-channel"),
            check=i18n.get("btn-earning.check"),
        )
    if screen.page == "advertise" and data["allowed"]:
        return dict(
            result, text=i18n.get("msg-earning-advertise", **data), support_text=data["support_url"]
        )
    main = i18n.get("msg-earning-main", **data)
    detail = i18n.get(
        "msg-earning-available-tasks" if data["has_tasks"] else "msg-earning-empty", **data
    )
    return dict(
        result,
        text=main + "\n" + detail,
        tasks=data["tasks"],
        advertise=i18n.get("btn-earning.advertise") if data["allowed"] else None,
    )


@router.post("/internal/telegram-ui")
async def render(screen: Screen, request: Request) -> dict:
    scope = request.state.dishka_container
    user = await (await scope.get(UserDao)).get_by_telegram_id(screen.telegram_id)
    if not user or user.is_blocked:
        raise HTTPException(403)
    hub = await scope.get(TranslatorHub)
    config = await scope.get(AppConfig)
    if screen.page == "language":
        return await language_page(scope, user, hub, config, screen)
    i18n = hub.get_translator_by_locale(user.language)
    settings = await scope.get(SettingsDao)
    if screen.page in {"menu", "text"}:
        return await profile(scope, user, i18n, settings, config, screen)
    if screen.page == "rules":
        url = (await settings.get()).requirements.rules_url
        return {
            "text": i18n.get("ntf-command.rules", url=escape(url))
            if url and url.startswith("https://")
            else ""
        }
    if screen.page in {"help", "paysupport"}:
        return {
            "text": i18n.get("ntf-command." + screen.page),
            "support": i18n.get("btn-menu.support"),
            "support_text": i18n.get("message." + screen.page, telegram_id=user.telegram_id),
        }
    return await tasks(scope, user, i18n, settings, screen)

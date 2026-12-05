import html
from typing import Any
from uuid import UUID, uuid4

from aiogram.enums import ButtonStyle, ContentType
from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager, ShowMode, Window
from aiogram_dialog.widgets.input import MessageInput
from aiogram_dialog.widgets.kbd import Button as DialogButton
from aiogram_dialog.widgets.style import Style
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject
from loguru import logger
from magic_filter import F

from src.application.common import TranslatorRunner
from src.application.common.dao import PlanDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.common.uow import UnitOfWork
from src.core.config import AppConfig
from src.core.constants import DATETIME_VIEW_FORMAT, USER_KEY
from src.core.enums import BannerName, BroadcastAudience, ToBeVpnNotificationButton
from src.infrastructure.database.dao.tobevpn_notification import (
    NotificationDraft,
    ToBeVpnNotificationDao,
)
from src.telegram.states import DashboardBroadcast
from src.telegram.widgets import Banner, I18nFormat, IgnoreUpdate
from src.telegram.widgets.kbd import Button, Column, Row, Select, SwitchTo

from .getters import plans_getter

GUESTS_ONLY_BUTTON = "guests_only"
TELEGRAM_LINKED_BUTTON = "TELEGRAM_LINKED"


@inject
async def open_tobevpn(
    callback: CallbackQuery,
    widget: DialogButton,
    manager: DialogManager,
    config: FromDishka[AppConfig],
    i18n: FromDishka[TranslatorRunner],
) -> None:
    if not config.tobevpn.is_enabled:
        await callback.answer(i18n.get("msg-tobevpn-broadcast-disabled"), show_alert=True)
        return
    manager.dialog_data["tobevpn"] = {}
    await manager.switch_to(DashboardBroadcast.TOBEVPN_AUDIENCE)


async def select_audience(
    callback: CallbackQuery, widget: DialogButton, manager: DialogManager
) -> None:
    if widget.widget_id is None:
        return
    guests_only = widget.widget_id == GUESTS_ONLY_BUTTON
    telegram_linked_only = widget.widget_id == TELEGRAM_LINKED_BUTTON
    audience = (
        BroadcastAudience.ALL
        if guests_only or telegram_linked_only
        else BroadcastAudience(widget.widget_id)
    )
    draft = manager.dialog_data["tobevpn"]
    draft.update(
        audience=audience.value,
        plan_id=None,
        plan_name="",
        guests_only=guests_only,
        telegram_linked_only=telegram_linked_only,
    )
    await manager.switch_to(
        DashboardBroadcast.TOBEVPN_PLAN
        if audience == BroadcastAudience.PLAN
        else DashboardBroadcast.TOBEVPN_CONTENT
    )


@inject
async def select_plan(
    callback: CallbackQuery,
    widget: Any,
    manager: DialogManager,
    plan_id: int,
    plan_dao: FromDishka[PlanDao],
    i18n: FromDishka[TranslatorRunner],
) -> None:
    plan = await plan_dao.get_by_id(plan_id)
    if plan is None or plan.is_trial:
        return
    manager.dialog_data["tobevpn"].update(plan_id=plan_id, plan_name=i18n.get(plan.name))
    await manager.switch_to(DashboardBroadcast.TOBEVPN_CONTENT)


@inject
async def enter_content(
    message: Message,
    widget: MessageInput,
    manager: DialogManager,
    i18n: FromDishka[TranslatorRunner],
) -> None:
    title, _, body = (message.text or "").strip().partition("\n")
    title, body = title.strip(), body.strip()
    if not 1 <= len(title) <= 100 or not 1 <= len(body) <= 3000:
        manager.show_mode = ShowMode.NO_UPDATE
        await message.answer(i18n.get("msg-tobevpn-broadcast-invalid"))
        return
    manager.dialog_data["tobevpn"].update(id=str(uuid4()), title=title, body=body)
    await manager.switch_to(DashboardBroadcast.TOBEVPN_PREVIEW, show_mode=ShowMode.DELETE_AND_SEND)


async def toggle_action(
    callback: CallbackQuery, widget: DialogButton, manager: DialogManager
) -> None:
    draft = manager.dialog_data["tobevpn"]
    action = widget.widget_id
    draft["action"] = None if draft.get("action") == action else action


async def tobevpn_preview(
    dialog_manager: DialogManager, config: AppConfig, **kwargs: Any
) -> dict[str, Any]:
    draft = dialog_manager.dialog_data["tobevpn"]
    guests_only = draft.get("guests_only", False)
    telegram_linked_only = draft.get("telegram_linked_only", False)
    action = draft.get("action")
    return {
        "audience_type": TELEGRAM_LINKED_BUTTON if telegram_linked_only else draft["audience"],
        "is_public": draft["audience"] == BroadcastAudience.ALL
        and not (guests_only or telegram_linked_only),
        "guests_only": guests_only,
        "plan_name": f" — {html.escape(draft['plan_name'])}" if draft["plan_name"] else "",
        "title": html.escape(draft["title"]),
        "body": html.escape(draft["body"]),
        "open_plans": action == ToBeVpnNotificationButton.PLANS,
        "open_channel": action == ToBeVpnNotificationButton.CHANNEL,
        "open_year_summary": action == ToBeVpnNotificationButton.YEAR_SUMMARY,
        "fcm_enabled": config.tobevpn.fcm_service_account_json is not None,
    }


@inject
async def tobevpn_view_getter(
    dialog_manager: DialogManager,
    notifications: FromDishka[ToBeVpnNotificationDao],
    **kwargs: Any,
) -> dict[str, Any]:
    notification_id = UUID(dialog_manager.dialog_data["tobevpn_notification_id"])
    publication = await notifications.get_publication(notification_id)
    if publication is None:
        return {"publication_available": False}

    notification, read_count, recipient_count = publication
    return {
        "publication_available": True,
        "can_delete": PermissionPolicy.has_permission(
            dialog_manager.middleware_data[USER_KEY], Permission.BROADCAST
        ),
        "notification_id": str(notification_id),
        "published_at": notification.published_at.strftime(DATETIME_VIEW_FORMAT),
        "is_public": notification.is_public,
        "guests_only": notification.guests_only,
        "read_count": read_count,
        "recipient_count": recipient_count,
        "title": html.escape(notification.title),
        "body": html.escape(notification.body),
    }


@inject
async def delete_tobevpn(
    callback: CallbackQuery,
    widget: Select,
    manager: DialogManager,
    notification_id: UUID,
    i18n: FromDishka[TranslatorRunner],
    notifications: FromDishka[ToBeVpnNotificationDao],
    uow: FromDishka[UnitOfWork],
) -> None:
    user = manager.middleware_data[USER_KEY]
    if not PermissionPolicy.has_permission(user, Permission.BROADCAST):
        return
    if str(notification_id) != manager.dialog_data.get("tobevpn_notification_id"):
        return

    await notifications.delete_publication(notification_id)
    await uow.commit()
    await manager.switch_to(DashboardBroadcast.LIST)
    await callback.answer(i18n.get("msg-tobevpn-broadcast-deleted"))


@inject
async def publish_tobevpn(
    callback: CallbackQuery,
    widget: DialogButton,
    manager: DialogManager,
    config: FromDishka[AppConfig],
    i18n: FromDishka[TranslatorRunner],
    notifications: FromDishka[ToBeVpnNotificationDao],
    uow: FromDishka[UnitOfWork],
) -> None:
    user = manager.middleware_data[USER_KEY]
    if not PermissionPolicy.has_permission(user, Permission.BROADCAST):
        return
    if not config.tobevpn.is_enabled:
        await callback.answer(i18n.get("msg-tobevpn-broadcast-disabled"), show_alert=True)
        return
    values = manager.dialog_data["tobevpn"]
    draft = NotificationDraft(
        id=UUID(values["id"]),
        title=values["title"],
        body=values["body"],
        audience=BroadcastAudience(values["audience"]),
        plan_id=values.get("plan_id"),
        action=values.get("action"),
        guests_only=values.get("guests_only", False),
        telegram_linked_only=values.get("telegram_linked_only", False),
    )
    queue_push = config.tobevpn.fcm_service_account_json is not None
    is_new = await notifications.publish(draft, queue_push=queue_push)
    await uow.commit()
    if is_new and queue_push:
        await kick_push_worker()
    await manager.switch_to(DashboardBroadcast.TOBEVPN_PUBLISHED)


async def kick_push_worker() -> None:
    from src.infrastructure.taskiq.tasks.tobevpn_notification import (  # noqa: PLC0415
        send_tobevpn_pushes,
    )

    try:
        # Dishka supplies the dependencies in the worker.
        await send_tobevpn_pushes.kiq()  # type: ignore[call-overload]
    except Exception:
        logger.warning("Could not start ToBeVPN push worker immediately; scheduled run will retry")


def audience_button(audience: BroadcastAudience, label: str) -> Button:
    return Button(I18nFormat(label), id=audience.value, on_click=select_audience)


tobevpn_audience = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-tobevpn-broadcast-audience"),
    Row(
        audience_button(BroadcastAudience.ALL, "btn-tobevpn-broadcast.all"),
        audience_button(BroadcastAudience.PLAN, "btn-broadcast.plan"),
    ),
    Row(
        Button(
            I18nFormat("btn-tobevpn-broadcast.guests"),
            id=GUESTS_ONLY_BUTTON,
            on_click=select_audience,
        ),
        Button(
            I18nFormat("btn-tobevpn-broadcast.telegram-linked"),
            id=TELEGRAM_LINKED_BUTTON,
            on_click=select_audience,
        ),
    ),
    Row(
        audience_button(BroadcastAudience.SUBSCRIBED, "btn-broadcast.subscribed"),
        audience_button(BroadcastAudience.UNSUBSCRIBED, "btn-broadcast.unsubscribed"),
    ),
    Row(
        audience_button(BroadcastAudience.EXPIRED, "btn-broadcast.expired"),
        audience_button(BroadcastAudience.TRIAL, "btn-broadcast.trial"),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.MAIN),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_AUDIENCE,
)

tobevpn_plan = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-broadcast-plan-select"),
    Column(
        Select(
            text=I18nFormat(
                "btn-broadcast.plan-title", name=F["item"]["name"], is_active=F["item"]["is_active"]
            ),
            id="plan",
            item_id_getter=lambda item: item["id"],
            items="plans",
            type_factory=int,
            on_click=select_plan,
        ),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.TOBEVPN_AUDIENCE),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_PLAN,
    getter=plans_getter,
)

tobevpn_content = Window(
    Banner(BannerName.DASHBOARD),
    I18nFormat("msg-tobevpn-broadcast-content"),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.TOBEVPN_AUDIENCE),
    MessageInput(enter_content, content_types=[ContentType.TEXT]),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_CONTENT,
)

tobevpn_confirm = Window(
    I18nFormat("msg-tobevpn-broadcast-preview"),
    Button(
        I18nFormat("btn-tobevpn-broadcast.action"),
        id=ToBeVpnNotificationButton.PLANS.value,
        on_click=toggle_action,
    ),
    Button(
        I18nFormat("btn-tobevpn-broadcast.open-channel"),
        id=ToBeVpnNotificationButton.CHANNEL.value,
        on_click=toggle_action,
    ),
    Button(
        I18nFormat("btn-tobevpn-broadcast.open-year-summary"),
        id=ToBeVpnNotificationButton.YEAR_SUMMARY.value,
        on_click=toggle_action,
    ),
    Button(
        I18nFormat("btn-tobevpn-broadcast.publish"),
        id="publish",
        on_click=publish_tobevpn,
        style=Style(ButtonStyle.SUCCESS),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.TOBEVPN_CONTENT),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_PREVIEW,
    getter=tobevpn_preview,
)

tobevpn_published = Window(
    I18nFormat("msg-tobevpn-broadcast-published"),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.MAIN),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_PUBLISHED,
)

tobevpn_view = Window(
    I18nFormat("msg-tobevpn-broadcast-view", F["publication_available"]),
    I18nFormat("msg-tobevpn-broadcast-unavailable", ~F["publication_available"]),
    SwitchTo(
        I18nFormat("btn-broadcast.refresh"),
        id="refresh",
        state=DashboardBroadcast.TOBEVPN_VIEW,
        when="publication_available",
    ),
    SwitchTo(
        I18nFormat("btn-tobevpn-broadcast.delete"),
        id="delete",
        state=DashboardBroadcast.TOBEVPN_DELETE,
        when="can_delete",
        style=Style(ButtonStyle.DANGER),
    ),
    SwitchTo(I18nFormat("btn-back.general"), id="back", state=DashboardBroadcast.LIST),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_VIEW,
    getter=tobevpn_view_getter,
)

tobevpn_delete = Window(
    I18nFormat("msg-tobevpn-broadcast-confirm-delete", F["publication_available"]),
    I18nFormat("msg-tobevpn-broadcast-unavailable", ~F["publication_available"]),
    Select(
        I18nFormat("btn-common.confirm-delete"),
        id="delete_confirm",
        item_id_getter=str,
        items=lambda data: [data["notification_id"]],
        type_factory=UUID,
        on_click=delete_tobevpn,
        when="can_delete",
        style=Style(ButtonStyle.DANGER),
    ),
    SwitchTo(I18nFormat("btn-common.cancel"), id="cancel", state=DashboardBroadcast.TOBEVPN_VIEW),
    IgnoreUpdate(),
    state=DashboardBroadcast.TOBEVPN_DELETE,
    getter=tobevpn_view_getter,
)

import html
from datetime import datetime
from operator import itemgetter
from typing import Any, cast

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import BotService, TranslatorRunner
from src.application.common.dao import BroadcastDao, PlanDao, SettingsDao
from src.application.dto import PlanDto
from src.core.constants import DATETIME_VIEW_FORMAT, USER_KEY
from src.core.enums import BroadcastChannel, BroadcastStatus
from src.core.utils.time import format_tobevpn_schedule
from src.infrastructure.database.dao.tobevpn_notification import ToBeVpnNotificationDao
from src.telegram.keyboards import CLOSE_BUTTON_ID, get_broadcast_buttons

TOBEVPN_BROADCAST_ID_PREFIX = "vpn_"


@inject
async def plans_getter(
    dialog_manager: DialogManager,
    plan_dao: FromDishka[PlanDao],
    i18n: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    plans: list[PlanDto] = await plan_dao.get_all()
    formatted_plans = [
        {
            "id": plan.id,
            "name": i18n.get(plan.name),
            "is_active": plan.is_active,
        }
        for plan in plans
        if not plan.is_trial
    ]

    return {
        "plans": formatted_plans,
        "is_repeat": bool(dialog_manager.dialog_data.get("is_repeat", False)),
    }


async def repeat_getter(
    dialog_manager: DialogManager,
    **kwargs: Any,
) -> dict[str, Any]:
    task_id = dialog_manager.dialog_data.get("task_id")
    return {
        "broadcast_id": str(task_id) if task_id else "",
        "exclude_delivered": dialog_manager.dialog_data.get("exclude_delivered", True),
        "is_repeat": dialog_manager.dialog_data.get("is_repeat", False),
    }


async def send_getter(
    dialog_manager: DialogManager,
    **kwargs: Any,
) -> dict[str, Any]:
    audience = dialog_manager.dialog_data["audience_type"]
    audience_count: int = dialog_manager.dialog_data["audience_count"]
    excluded_telegram_ids: list[int] = dialog_manager.dialog_data.get(
        "excluded_telegram_ids", []
    )
    exclude_registered_older_than_days = dialog_manager.dialog_data.get(
        "exclude_registered_older_than_days"
    )
    scheduled_at = dialog_manager.dialog_data.get("scheduled_at")
    channel = BroadcastChannel(dialog_manager.dialog_data.get("channel", "TELEGRAM"))

    return {
        "audience_type": audience,
        "audience_count": audience_count,
        "exclude_delivered": dialog_manager.dialog_data.get("exclude_delivered", True),
        "excluded_users_count": len(excluded_telegram_ids),
        "registration_exclusion_days": exclude_registered_older_than_days or 0,
        "is_repeat": bool(dialog_manager.dialog_data.get("is_repeat", False)),
        "is_draft": bool(dialog_manager.dialog_data.get("draft_id")),
        "channel": channel,
        "is_email": channel == BroadcastChannel.EMAIL,
        "is_channel": channel == BroadcastChannel.CHANNEL,
        "channel_id": str(dialog_manager.dialog_data.get("channel_id") or "—"),
        "email_subject": html.escape(dialog_manager.dialog_data.get("email_subject") or "—"),
        "scheduled_at": format_tobevpn_schedule(datetime.fromisoformat(scheduled_at))
        if scheduled_at
        else "",
    }


async def link_preview_getter(
    dialog_manager: DialogManager,
    **kwargs: Any,
) -> dict[str, Any]:
    payload = dialog_manager.dialog_data.get("payload", {})
    return {
        "link_preview_enabled": payload.get("link_preview_enabled", False),
        "can_preview_links": (
            not payload.get("media_type")
            and dialog_manager.dialog_data.get("channel") != BroadcastChannel.EMAIL
        ),
    }


async def excluded_users_getter(
    dialog_manager: DialogManager,
    **kwargs: Any,
) -> dict[str, Any]:
    excluded_telegram_ids: list[int] = dialog_manager.dialog_data.get(
        "excluded_telegram_ids", []
    )
    visible_ids = excluded_telegram_ids[:20]
    ids_text = ", ".join(str(telegram_id) for telegram_id in visible_ids) or "—"
    if len(excluded_telegram_ids) > len(visible_ids):
        ids_text += f" … (+{len(excluded_telegram_ids) - len(visible_ids)})"
    exclude_registered_older_than_days = dialog_manager.dialog_data.get(
        "exclude_registered_older_than_days"
    )

    return {
        "excluded_users_count": len(excluded_telegram_ids),
        "excluded_user_ids": ids_text,
        "audience_count": dialog_manager.dialog_data["audience_count"],
        "registration_exclusion_days": exclude_registered_older_than_days or 0,
        "registration_exclusion_periods": [
            {
                "days": days,
                "selected": (days or None) == exclude_registered_older_than_days,
            }
            for days in (0, 7, 30, 90)
        ],
        "has_excluded_users": bool(
            excluded_telegram_ids or exclude_registered_older_than_days
        ),
    }


@inject
async def buttons_getter(
    dialog_manager: DialogManager,
    bot_service: FromDishka[BotService],
    settings_dao: FromDishka[SettingsDao],
    i18n: FromDishka[TranslatorRunner],
    **kwargs: Any,
) -> dict[str, Any]:
    buttons = dialog_manager.dialog_data.get("buttons", [])
    user = dialog_manager.middleware_data[USER_KEY]
    settings = await settings_dao.get()

    all_buttons = get_broadcast_buttons(
        support_url=bot_service.get_support_url(
            text=i18n.get("message.help", telegram_id=user.telegram_id)
        ),
        is_referral_enable=settings.referral.enable,
    )
    selected_by_text = {button["text"]: button["selected"] for button in buttons}
    payload = dialog_manager.dialog_data.get("payload", {})
    if not buttons:
        for row in (payload.get("reply_markup") or {}).get("inline_keyboard", ()):
            for button in row:
                selected_by_text[button["text"]] = True
        selected_by_text[all_buttons[-1].text] = not payload.get("disable_default_markup", False)
    buttons = [
        {
            "id": CLOSE_BUTTON_ID if index == len(all_buttons) - 1 else index,
            "text": btn.text,
            "selected": selected_by_text.get(btn.text, index == len(all_buttons) - 1),
        }
        for index, btn in enumerate(all_buttons)
    ]
    dialog_manager.dialog_data["buttons"] = buttons

    custom_button: dict[str, Any] = dialog_manager.dialog_data.get("custom_button", {})
    custom_text = custom_button.get("text")

    return {
        "buttons": buttons,
        "custom_button_label": (
            custom_text if custom_text else i18n.get("btn-broadcast.custom-button")
        ),
        "custom_button_enabled": bool(custom_button.get("enabled", False)),
    }


async def custom_button_getter(
    dialog_manager: DialogManager,
    **kwargs: Any,
) -> dict[str, Any]:
    custom_button: dict[str, Any] = dialog_manager.dialog_data.get("custom_button", {})
    text = custom_button.get("text", "")
    url = custom_button.get("url", "")

    return {
        "custom_button_text": html.escape(text) if text else "—",
        "custom_button_url": html.escape(url) if url else "—",
        "has_custom_button": bool(custom_button),
        "custom_button_ready": bool(text and url),
        "custom_button_enabled": bool(custom_button.get("enabled", False)),
    }


@inject
async def list_getter(
    dialog_manager: DialogManager,
    broadcast_dao: FromDishka[BroadcastDao],
    notifications: FromDishka[ToBeVpnNotificationDao],
    **kwargs: Any,
) -> dict[str, Any]:
    entries = [
        (
            broadcast.scheduled_at
            if broadcast.status == BroadcastStatus.SCHEDULED and broadcast.scheduled_at
            else cast(datetime, broadcast.created_at),
            {
                "id": str(broadcast.task_id),
                "label": "btn-broadcast.title",
                "status": broadcast.status,
                "is_scheduled": broadcast.status == BroadcastStatus.SCHEDULED,
            },
        )
        for broadcast in await broadcast_dao.get_all(include_messages=False)
    ]
    entries.extend(
        (
            published_at,
            {
                "id": f"{TOBEVPN_BROADCAST_ID_PREFIX}{notification_id}",
                "label": (
                    "btn-tobevpn-broadcast.scheduled-title"
                    if scheduled
                    else "btn-tobevpn-broadcast.title"
                ),
                "is_scheduled": scheduled,
                # Keep a title from being interpreted as custom emoji markup in the button.
                "title": title.replace("<", "‹").replace(">", "›"),
            },
        )
        for notification_id, title, published_at, scheduled in await notifications.list_published()
    )
    entries.sort(key=itemgetter(0), reverse=True)

    return {
        "broadcasts": [
            {
                **entry,
                "created_at": (
                    format_tobevpn_schedule(date)
                    if entry.get("is_scheduled")
                    else date.strftime(DATETIME_VIEW_FORMAT)
                ),
            }
            for date, entry in entries
        ]
    }


@inject
async def view_getter(
    dialog_manager: DialogManager,
    broadcast_dao: FromDishka[BroadcastDao],
    **kwargs: Any,
) -> dict[str, Any]:
    task_id = dialog_manager.dialog_data.get("task_id")

    if not task_id:
        raise ValueError("Task ID not found in dialog data")

    broadcast = await broadcast_dao.get_by_task_id(task_id, include_messages=False)

    if not broadcast:
        raise ValueError(f"Broadcast '{task_id}' not found")

    return {
        "broadcast_id": str(broadcast.task_id),
        "broadcast_status": broadcast.status,
        "audience_type": broadcast.audience,
        "created_at": broadcast.created_at.strftime(DATETIME_VIEW_FORMAT),  # type: ignore[union-attr]
        "total_count": broadcast.total_count,
        "success_count": broadcast.success_count,
        "failed_count": broadcast.failed_count,
        "channel": broadcast.channel,
        "is_email": broadcast.channel == BroadcastChannel.EMAIL,
        "scheduled_at": (
            format_tobevpn_schedule(broadcast.scheduled_at) if broadcast.scheduled_at else ""
        ),
        "can_repeat": broadcast.status in (
            BroadcastStatus.COMPLETED, BroadcastStatus.CANCELED, BroadcastStatus.ERROR
        ) and bool(broadcast.payload),
        "can_copy": broadcast.status != BroadcastStatus.DELETED and bool(broadcast.payload),
        "can_cancel": broadcast.status in (BroadcastStatus.PROCESSING, BroadcastStatus.SCHEDULED),
        "can_delete": broadcast.status in (
            BroadcastStatus.DRAFT, BroadcastStatus.COMPLETED,
            BroadcastStatus.CANCELED, BroadcastStatus.ERROR,
        ),
        "is_draft": broadcast.status == BroadcastStatus.DRAFT,
    }

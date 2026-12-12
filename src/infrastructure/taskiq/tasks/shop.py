import asyncio
import json
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from dishka.integrations.taskiq import FromDishka, inject
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common import Remnawave
from src.application.common.dao import SettingsDao
from src.application.dto import MessagePayloadDto
from src.application.services.trial_captcha import SURGE_KEY
from src.core.constants import TIME_1H, TTL_7D
from src.core.enums import SystemNotificationType
from src.core.utils.panel_identity import PanelUserRef
from src.core.utils.time import datetime_now, shop_zone
from src.infrastructure.database.dao.shop_report import report_data, service_problems
from src.infrastructure.services.email_sender import SMTP_FAILURE_KEY
from src.infrastructure.services.notification import NotificationService
from src.infrastructure.taskiq.broker import broker

_STATE = "remnashop:service_alerts"


def report_window(now: datetime, zone: tzinfo, hour: int) -> tuple[datetime, datetime] | None:
    local = now.astimezone(zone)
    if local.hour != hour or local.minute < 5:
        return None
    today = local.date()
    return (
        datetime.combine(today - timedelta(days=1), time.min, tzinfo=zone),
        datetime.combine(today, time.min, tzinfo=zone),
    )


async def never_connected(panel: Remnawave, refs: set[PanelUserRef]) -> str:
    """Match both v2 UUIDs and v3 numeric IDs. Never interpret a missing row as disconnected."""
    remaining = refs.copy()
    count = offset = 0
    try:
        async with asyncio.timeout(45):
            while remaining:
                page = await panel.get_all_users(limit=500, offset=offset)
                if not page:
                    break
                for user in page:
                    identifiers = {user.id, user.uuid} - {None}
                    if remaining.intersection(identifiers):
                        remaining.difference_update(identifiers)
                        count += int(user.first_connected_at is None)
                offset += len(page)
    except Exception as error:
        logger.warning("Panel connection statistics unavailable ({})", type(error).__name__)
        return "—"
    return "—" if remaining else str(count)


@broker.task(schedule=[{"cron": "*/5 * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def send_daily_report(
    settings_dao: FromDishka[SettingsDao],
    session: FromDishka[AsyncSession],
    redis: FromDishka[Redis],
    notifier: FromDishka[NotificationService],
    panel: FromDishka[Remnawave],
) -> None:
    settings = (await settings_dao.get()).notifications
    kind = SystemNotificationType.DAILY_REPORT
    if not settings.is_enabled(kind):
        return
    now = datetime_now()
    zone = shop_zone(settings.shop_timezone)
    window = report_window(now, zone, settings.daily_report_hour)
    if window is None:
        return
    start, end = window
    key = f"remnashop:daily_report:{start.date().isoformat()}"
    if not await redis.set(key, "1", nx=True, ex=TTL_7D):
        return
    try:
        data, refs = await report_data(session, start, end, now)
        await session.commit()  # return the connection before paging through the panel
        data.update(
            day=start.strftime("%d.%m.%Y"),
            zone=zone.key,
            never=await never_connected(panel, refs) if len(refs) == data["active_paid"] else "—",
        )
        await notifier.notify_system(
            MessagePayloadDto(
                i18n_key="event-shop-report",
                i18n_kwargs=data,
                delete_after=None,
                disable_default_markup=False,
            ),
            notification_type=kind,
        )
    except Exception:
        await redis.delete(key)
        raise


def advance_alerts(
    previous: dict[str, int], problems: dict[str, int]
) -> tuple[dict[str, int], dict[str, bool]]:
    # -1 is the first bad SMTP sample. 0..2 count good samples since an alert.
    state: dict[str, int] = {}
    changes: dict[str, bool] = {}
    for key in problems:
        if key == "smtp" and key not in previous:
            state[key] = -1
            continue
        if previous.get(key, -1) < 0:
            changes[key] = True
        state[key] = 0
    for key, good in previous.items():
        if key in problems or good < 0:
            continue
        if good + 1 >= 3:
            changes[key] = False
        else:
            state[key] = good + 1
    return state, changes


def alert_payload(key: str, active: bool, value: int) -> MessagePayloadDto:
    kind, _, gateway = key.partition(":")
    data: dict[str, Any] = {"kind": kind, "gateway": gateway, "value": value}
    return MessagePayloadDto(
        i18n_key="event-service-alert" if active else "event-service-recovered",
        i18n_kwargs=data,
        delete_after=None,
        disable_default_markup=False,
    )


@broker.task(schedule=[{"cron": "* * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def check_service_alerts(
    settings_dao: FromDishka[SettingsDao],
    session: FromDishka[AsyncSession],
    redis: FromDishka[Redis],
    notifier: FromDishka[NotificationService],
) -> None:
    now = datetime_now()
    if not await redis.set(f"{_STATE}:{int(now.timestamp()) // 60}", "1", nx=True, ex=120):
        return
    kind = SystemNotificationType.SERVICE_ALERT
    enabled = (await settings_dao.get()).notifications.is_enabled(kind)
    problems = await service_problems(session, now)
    await session.commit()
    if await redis.exists(SMTP_FAILURE_KEY):
        problems["smtp"] = 1
    if "signup" in problems or "trial" in problems:
        await redis.set(SURGE_KEY, "1", ex=TIME_1H)
    if not enabled:
        await redis.delete(_STATE)
        return
    state, changes = advance_alerts(json.loads(await redis.get(_STATE) or "{}"), problems)
    for key, active in changes.items():
        await notifier.notify_system(
            alert_payload(key, active, problems.get(key, 0)), notification_type=kind
        )
    await redis.set(_STATE, json.dumps(state))


@broker.task(schedule=[{"cron": "* * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def drain_admin_telegram(notifier: FromDishka[NotificationService]) -> None:
    await notifier.admin_queue.drain()

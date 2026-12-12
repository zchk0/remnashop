import smtplib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from fakeredis.aioredis import FakeRedis
from redis.exceptions import RedisError

from src.application.dto import MediaDescriptorDto, SettingsDto
from src.application.dto.settings import NotificationsSettingsDto
from src.application.events.system import NodeConnectionLostEvent, NodeConnectionRestoredEvent
from src.application.services.remnawave import RemnaWebhookService
from src.application.use_cases.settings.commands.notifications import ReportSchedule
from src.core.enums import MediaType, SystemNotificationType
from src.core.exceptions import EmailDeliveryError
from src.infrastructure.database.dao.shop_report import is_surge
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.services import admin_telegram
from src.infrastructure.services.admin_telegram import AdminCard, AdminTelegramQueue
from src.infrastructure.services.email_sender import SMTP_FAILURE_KEY, SmtpEmailSender
from src.infrastructure.taskiq.tasks import shop

NOW = datetime(2026, 12, 31, 17, 5, tzinfo=UTC)


def test_old_settings_preserve_routes_and_disable_new_financial_report():
    settings = (
        RetortProvider()
        .get_retort()
        .load(
            {"settings": {"SUBSCRIPTION": False}, "default_route": {"chat_id": -123}},
            NotificationsSettingsDto,
        )
    )
    assert not settings.is_enabled(SystemNotificationType.DAILY_REPORT)
    assert not settings.is_enabled(SystemNotificationType.SUBSCRIPTION)
    assert settings.is_enabled(SystemNotificationType.SERVICE_ALERT)
    assert settings.shop_timezone == "UTC" and settings.daily_report_hour == 0
    settings.toggle(SystemNotificationType.DAILY_REPORT)
    assert settings.is_enabled(SystemNotificationType.DAILY_REPORT)
    assert settings.resolve_route(SystemNotificationType.DAILY_REPORT).chat_id == -123


@pytest.mark.parametrize(
    ("zone", "hour"), [("unknown/time", 0), ("UTC", -1), ("UTC", 24), ("../etc", 5)]
)
def test_bad_schedule(zone, hour):
    with pytest.raises(ValueError):
        ReportSchedule(zone, hour)


def test_report_for_previous_shop_day_and_dst():
    zone = ZoneInfo("Asia/Novosibirsk")
    start, end = shop.report_window(NOW, zone, 0)
    assert start.astimezone(UTC) == datetime(2026, 12, 30, 17, tzinfo=UTC)
    assert end.astimezone(UTC) == datetime(2026, 12, 31, 17, tzinfo=UTC)
    assert shop.report_window(NOW, zone, 23) is None
    assert shop.report_window(NOW.replace(minute=0), zone, 0) is None
    start, end = shop.report_window(
        datetime(2026, 3, 30, 7, 5, tzinfo=UTC), ZoneInfo("Europe/Berlin"), 9
    )
    assert end.timestamp() - start.timestamp() == 23 * 3600


async def test_daily_report_releases_failed_claim_and_skips_duplicate(monkeypatch):
    settings = SettingsDto()
    settings.notifications.shop_timezone = "Asia/Novosibirsk"
    dao = SimpleNamespace(get=AsyncMock(return_value=settings))
    redis = FakeRedis(decode_responses=True)
    session, notifier = AsyncMock(), AsyncMock()
    query = AsyncMock(side_effect=[RuntimeError(), ({"active_paid": 0}, set())])
    monkeypatch.setattr(shop, "report_data", query)
    monkeypatch.setattr(shop, "datetime_now", lambda: NOW)
    tick = shop.send_daily_report.original_func.__dishka_orig_func__
    args = dao, session, redis, notifier, AsyncMock()
    await tick(*args)
    assert not await redis.dbsize()
    settings.notifications.toggle(SystemNotificationType.DAILY_REPORT)
    with pytest.raises(RuntimeError):
        await tick(*args)
    assert not await redis.exists("remnashop:daily_report:2026-12-31")
    await tick(*args)
    await tick(*args)
    assert await redis.ttl("remnashop:daily_report:2026-12-31") > 86400
    assert query.await_count == 2
    notifier.notify_system.assert_awaited_once()
    assert notifier.notify_system.await_args.args[0].i18n_kwargs["day"] == "31.12.2026"


async def test_connection_count_with_v2_v3_and_missing_users():
    uid = uuid4()
    panel = AsyncMock()
    panel.get_all_users.side_effect = [
        [
            SimpleNamespace(id=1, uuid=uid, first_connected_at=None),
            SimpleNamespace(id=2, uuid=None, first_connected_at=NOW),
        ],
        [],
        RuntimeError(),
    ]
    assert await shop.never_connected(panel, {uid, 2}) == "1"
    assert await shop.never_connected(panel, {3}) == "—"
    assert await shop.never_connected(panel, {4}) == "—"


def test_surge_thresholds_use_preceding_seven_days():
    assert not is_surge(29, 0, 30)
    assert is_surge(30, 0, 30)
    assert not is_surge(19, 0, 20)
    assert is_surge(20, 0, 20)
    assert not is_surge(49, 1680, 30)
    assert is_surge(50, 1680, 30)


def test_alerts_are_independent_and_recovery_requires_three_clear_checks():
    problems = {"smtp": 1, "gateway:PLATEGA": 5, "outbox": 2, "trial": 20}
    state, changes = shop.advance_alerts({}, problems)
    assert changes == {"gateway:PLATEGA": True, "outbox": True, "trial": True}
    state, changes = shop.advance_alerts(state, problems)
    assert changes == {"smtp": True}
    state, changes = shop.advance_alerts(state, {**problems, "outbox": 3})
    assert not changes
    for _ in range(2):
        state, changes = shop.advance_alerts(state, {})
        assert not changes
    state, changes = shop.advance_alerts(state, {"trial": 25})
    assert changes == {"gateway:PLATEGA": False, "smtp": False, "outbox": False}
    assert state == {"trial": 0}
    assert shop.advance_alerts({"smtp": -1}, {}) == ({}, {})


async def test_surge_sets_marker_even_with_muted_alerts(monkeypatch):
    settings = SettingsDto()
    settings.notifications.toggle(SystemNotificationType.SERVICE_ALERT)
    redis, notifier = FakeRedis(decode_responses=True), AsyncMock()
    monkeypatch.setattr(shop, "datetime_now", lambda: NOW)
    query = AsyncMock(return_value={"signup": 30})
    monkeypatch.setattr(shop, "service_problems", query)
    tick = shop.check_service_alerts.original_func.__dishka_orig_func__
    for _ in range(2):
        await tick(
            SimpleNamespace(get=AsyncMock(return_value=settings)), AsyncMock(), redis, notifier
        )
    assert 3590 <= await redis.ttl(shop.SURGE_KEY) <= 3600
    query.assert_awaited_once()
    notifier.notify_system.assert_not_awaited()


async def test_smtp_failure_clears_after_success_and_ignores_address_refusals(monkeypatch):
    redis = AsyncMock()
    sender = SmtpEmailSender(Mock(), redis)
    send = Mock(side_effect=[smtplib.SMTPRecipientsRefused({}), TimeoutError(), None, None])
    monkeypatch.setattr(sender, "_send_sync", send)
    for _ in range(2):
        with pytest.raises(EmailDeliveryError):
            await sender.send(to="example@example.org", subject="test", body="test")
    redis.set.assert_awaited_once_with(SMTP_FAILURE_KEY, "1", ex=86400)
    await sender.send(to="example@example.org", subject="test", body="test")
    redis.delete.assert_awaited_once_with(SMTP_FAILURE_KEY)
    redis.delete.side_effect = RedisError()
    await sender.send(to="example@example.org", subject="test", body="test")


async def test_flood_holds_admin_cards_in_order_with_keyboard_and_media():
    redis = FakeRedis(decode_responses=True)
    flood = TelegramRetryAfter(
        method=SendMessage(chat_id=1, text="x"), message="wait", retry_after=42
    )
    send = AsyncMock(side_effect=[flood, None, None])
    queue = AdminTelegramQueue(redis, send)
    card = AdminCard(
        chat_id=-10,
        thread_id=2,
        text="first",
        markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="button", callback_data="open")]]
        ),
        media=MediaDescriptorDto(kind="bytes", value="dGVzdA==", filename="test.txt"),
        media_type=MediaType.DOCUMENT,
    )
    second = AdminCard(chat_id=2, text="second")
    await queue.deliver(card)
    await queue.deliver(second)
    assert 40 <= await redis.ttl(admin_telegram._HOLD) <= 42
    await queue.drain()
    assert await redis.llen(admin_telegram._QUEUE) == 2
    await redis.delete(admin_telegram._HOLD, admin_telegram._QUEUE + ":drain")
    await queue.drain()
    assert [call.args[0] for call in send.await_args_list] == [card, card, second]
    assert not await redis.llen(admin_telegram._QUEUE)


@pytest.mark.parametrize(
    ("name", "event_type"),
    [
        ("node.connection_lost", NodeConnectionLostEvent),
        ("node.connection_restored", NodeConnectionRestoredEvent),
    ],
)
async def test_node_uses_event_timestamp_even_if_panel_checked_again(name, event_type):
    service = SimpleNamespace(event_bus=AsyncMock())
    node = SimpleNamespace(
        name="n",
        address="example.org",
        port=443,
        country_code="DE",
        traffic_used_bytes=100,
        traffic_limit_bytes=None,
        last_status_message=None,
        last_status_change=NOW + timedelta(hours=2),
    )
    await RemnaWebhookService.handle_node_event(service, name, node, NOW)
    event = service.event_bus.publish.await_args.args[0]
    assert isinstance(event, event_type)
    assert event.occurred_at == NOW
    assert event.last_status_change == "31.12.26 17:05:00"

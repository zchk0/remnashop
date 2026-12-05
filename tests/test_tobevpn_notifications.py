import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from aiogram.enums import ButtonStyle
from aiogram_dialog import ShowMode
from fastapi import HTTPException, Response
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql

from src.application.common import Notifier, TranslatorRunner
from src.application.common.dao import BroadcastDao
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.application.dto.device import AuthTokenDto
from src.core.config import AppConfig
from src.core.config.tobevpn import FcmServiceAccount
from src.core.constants import ASSETS_DIR, CONFIG_KEY, CONTAINER_KEY, USER_KEY
from src.core.enums import BroadcastAudience, BroadcastStatus, Role
from src.core.utils.time import parse_tobevpn_schedule
from src.infrastructure.database.dao.tobevpn_notification import (
    NotificationDraft,
    NotificationReader,
    ToBeVpnNotificationDao,
)
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.services.fcm import FcmClient
from src.infrastructure.services.i18n import LayeredFileStorage
from src.infrastructure.services.translator import TranslatorRunnerImpl
from src.telegram.routers.dashboard.broadcast.dialog import broadcast
from src.telegram.routers.dashboard.broadcast.dialog import list as broadcast_list
from src.telegram.routers.dashboard.broadcast.tobevpn import (
    GUESTS_ONLY_BUTTON,
    TELEGRAM_LINKED_BUTTON,
    enter_content,
    enter_schedule,
    publish_tobevpn,
    select_audience,
    tobevpn_audience,
    tobevpn_confirm,
    tobevpn_delete,
    tobevpn_view,
)
from src.telegram.states import DashboardBroadcast
from src.web.endpoints.device_notifications import get_notification, notification_reader
from src.web.endpoints.devices import AuthRequest, DeviceAuthContext, _create_auth_token


@pytest.mark.parametrize("push_enabled", [False, True])
@pytest.mark.parametrize(
    ("audience_button_id", "guests_only"),
    [
        (BroadcastAudience.ALL.value, False),
        (GUESTS_ONLY_BUTTON, True),
        (TELEGRAM_LINKED_BUTTON, False),
    ],
)
async def test_entering_broadcast_text_loads_the_preview_with_middleware_config(
    push_enabled, audience_button_id, guests_only
):
    credentials = SecretStr("test") if push_enabled else None
    config = SimpleNamespace(tobevpn=SimpleNamespace(fcm_service_account_json=credentials))
    translator = SimpleNamespace(get=MagicMock(side_effect=lambda key, **kwargs: key))
    dependencies = {AppConfig: config, TranslatorRunner: translator}
    manager = SimpleNamespace(
        dialog_data={"tobevpn": {}},
        is_preview=lambda: False,
        switch_to=AsyncMock(),
        middleware_data={
            CONFIG_KEY: config,
            CONTAINER_KEY: SimpleNamespace(
                get=AsyncMock(side_effect=lambda dependency, **kwargs: dependencies[dependency])
            ),
        },
    )
    manager.middleware_data["dialog_manager"] = manager
    audience_keyboard = await tobevpn_audience.keyboard.render_keyboard({}, manager)
    assert [GUESTS_ONLY_BUTTON, TELEGRAM_LINKED_BUTTON] in [
        [button.callback_data for button in row] for row in audience_keyboard
    ]
    button = tobevpn_audience.keyboard.find(audience_button_id)
    assert button is not None
    await select_audience(None, button, manager)
    manager.switch_to.assert_awaited_once_with(DashboardBroadcast.TOBEVPN_CONTENT)
    manager.switch_to.reset_mock()

    invalid_message = SimpleNamespace(text="Only a title", answer=AsyncMock())
    await enter_content(invalid_message, None, manager)
    invalid_message.answer.assert_awaited_once()
    assert manager.show_mode is ShowMode.NO_UPDATE
    manager.switch_to.assert_not_awaited()

    await enter_content(SimpleNamespace(text="Title <test>\nBody & details"), None, manager)
    manager.switch_to.assert_awaited_once_with(
        DashboardBroadcast.TOBEVPN_PREVIEW, show_mode=ShowMode.DELETE_AND_SEND
    )

    dialog = SimpleNamespace(load_data=AsyncMock(return_value={}))
    preview = await tobevpn_confirm.load_data(dialog, manager)
    assert preview["title"] == "Title &lt;test&gt;"
    assert preview["body"] == "Body &amp; details"
    assert preview["guests_only"] is guests_only
    assert preview["is_public"] is (audience_button_id == BroadcastAudience.ALL.value)
    if audience_button_id == TELEGRAM_LINKED_BUTTON:
        assert preview["audience_type"] == "TELEGRAM_LINKED"
    assert preview["fcm_enabled"] is push_enabled
    keyboard = await tobevpn_confirm.keyboard.render_keyboard(preview, manager)
    assert any(button.callback_data == "year_summary" for row in keyboard for button in row)
    publish_button = next(
        button for row in keyboard for button in row if button.callback_data == "publish"
    )
    assert publish_button.style == ButtonStyle.SUCCESS


@pytest.mark.parametrize(
    ("audience_button_id", "audience", "guests_only", "action"),
    [
        (GUESTS_ONLY_BUTTON, BroadcastAudience.ALL, True, "channel"),
        (BroadcastAudience.SUBSCRIBED.value, BroadcastAudience.SUBSCRIBED, False, "year_summary"),
        (TELEGRAM_LINKED_BUTTON, BroadcastAudience.ALL, False, "year_summary"),
    ],
)
async def test_publishing_broadcast_saves_audience_and_action(
    audience_button_id, audience, guests_only, action
):
    config = SimpleNamespace(
        tobevpn=SimpleNamespace(is_enabled=True, fcm_service_account_json=None)
    )
    notifications = SimpleNamespace(publish=AsyncMock(return_value=True))
    uow = SimpleNamespace(commit=AsyncMock())
    dependencies = {
        AppConfig: config,
        TranslatorRunner: SimpleNamespace(),
        ToBeVpnNotificationDao: notifications,
        UnitOfWork: uow,
    }
    manager = SimpleNamespace(
        dialog_data={"tobevpn": {"id": str(uuid4()), "title": "Title", "body": "Body"}},
        switch_to=AsyncMock(),
        middleware_data={
            USER_KEY: UserDto(id=1, telegram_id=1, name="Admin", role=Role.OWNER),
            CONTAINER_KEY: SimpleNamespace(
                get=AsyncMock(side_effect=lambda dependency, **kwargs: dependencies[dependency])
            ),
        },
    )
    await select_audience(None, tobevpn_audience.keyboard.find(audience_button_id), manager)
    dialog = SimpleNamespace()
    await tobevpn_confirm.process_callback(SimpleNamespace(data="plans"), dialog, manager)
    assert manager.dialog_data["tobevpn"]["action"] == "plans"
    await tobevpn_confirm.process_callback(SimpleNamespace(data=action), dialog, manager)
    assert manager.dialog_data["tobevpn"]["action"] == action
    await tobevpn_confirm.process_callback(SimpleNamespace(data=action), dialog, manager)
    assert manager.dialog_data["tobevpn"]["action"] is None
    await tobevpn_confirm.process_callback(SimpleNamespace(data=action), dialog, manager)
    await publish_tobevpn(None, None, manager)

    draft = notifications.publish.await_args.args[0]
    assert draft.audience == audience
    assert draft.guests_only is guests_only
    assert draft.telegram_linked_only is (audience_button_id == TELEGRAM_LINKED_BUTTON)
    assert draft.action == action
    uow.commit.assert_awaited_once()
    assert manager.switch_to.await_args.args == (DashboardBroadcast.TOBEVPN_PUBLISHED,)


@pytest.mark.parametrize("scheduled", [False, True])
async def test_linked_telegram_broadcast_targets_linked_accounts_and_verified_android_sessions(
    scheduled, monkeypatch
):
    now = datetime(2026, 12, 5, tzinfo=UTC)
    send_at = datetime(2027, 1, 1, 3, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("src.infrastructure.database.dao.tobevpn_notification.datetime", Clock)
    draft = NotificationDraft(
        id=uuid4(),
        title="Title",
        body="Body",
        audience=BroadcastAudience.ALL,
        plan_id=None,
        action="year_summary",
        telegram_linked_only=True,
        scheduled_at=send_at if scheduled else None,
    )
    session = SimpleNamespace(scalar=AsyncMock(return_value=draft.id), execute=AsyncMock())
    dao = ToBeVpnNotificationDao(session)
    assert await dao.publish(draft, queue_push=True)
    values = session.scalar.await_args.args[0].compile().params
    assert values["is_public"] is False
    if scheduled:
        session.execute.assert_not_awaited()
        assert values["published_at"] == send_at
        notification = SimpleNamespace(**values)
        session.scalars = AsyncMock(return_value=[])
        await dao.publish_due(limit=16)
        session.execute.assert_not_awaited()
        due = session.scalars.await_args.args[0].compile(dialect=postgresql.dialect())
        assert "published_at <=" in str(due)
        assert "FOR UPDATE SKIP LOCKED" in str(due)
        assert now in due.params.values()

        now = send_at
        session.scalars.return_value = [notification]
        await dao.publish_due(limit=16)
        assert notification.scheduled_delivery is None
        assert notification.published_at == send_at

    visible = str(dao._visible(NotificationReader(key="u:1", user_id=1, is_guest=False)))
    assert "scheduled_delivery IS NULL" in visible
    assert "published_at <= now()" in visible

    with create_engine("sqlite://").begin() as connection:
        for statement in (
            "CREATE TABLE users (id INTEGER, telegram_id INTEGER, is_blocked BOOLEAN)",
            "INSERT INTO users VALUES (1, 101, 0), (2, 102, 0), (3, 103, 0), (4, 104, 1)",
            "CREATE TABLE linked_devices (device_id TEXT, telegram_id INTEGER)",
            "INSERT INTO linked_devices VALUES ('phone', 101), ('unverified', 101),"
            " ('tv', 102), ('blocked', 104), ('guest', NULL)",
            "CREATE TABLE device_sessions (device_id TEXT, session_id TEXT, platform TEXT,"
            " revoked_at TEXT, refresh_expires_at TEXT, push_token TEXT,"
            " verified_telegram_id INTEGER)",
            "INSERT INTO device_sessions VALUES"
            " ('phone', 'session1', 'android', NULL, '2099-01-01', 'token1', 101),"
            " ('unverified', 'session2', 'android', NULL, '2099-01-01', 'token2', NULL),"
            " ('tv', 'session3', 'android_tv', NULL, '2099-01-01', 'token3', 102),"
            " ('blocked', 'session4', 'android', NULL, '2099-01-01', 'token4', 104),"
            " ('guest', 'session5', 'android', NULL, '2099-01-01', 'token5', NULL)",
            "CREATE TABLE tobevpn_notification_recipients (notification_id TEXT, user_id INTEGER)",
            "CREATE TABLE tobevpn_push_deliveries (notification_id TEXT, device_id TEXT,"
            " device_session_id TEXT, available_at TEXT, attempts INTEGER)",
        ):
            connection.exec_driver_sql(statement)

        for call in session.execute.await_args_list:
            connection.execute(call.args[0])

        recipients = connection.exec_driver_sql(
            "SELECT user_id FROM tobevpn_notification_recipients ORDER BY user_id"
        ).scalars()
        pushes = connection.exec_driver_sql(
            "SELECT device_id FROM tobevpn_push_deliveries"
        ).scalars()
        assert list(recipients) == [1, 2]
        assert list(pushes) == ["phone"]


def test_tobevpn_schedule_uses_novosibirsk_time_or_the_explicit_offset():
    assert parse_tobevpn_schedule("01.01.2027 10:00") == datetime(2027, 1, 1, 3, tzinfo=UTC)
    assert parse_tobevpn_schedule("01.01.2027 10:00 +03:00") == datetime(2027, 1, 1, 7, tzinfo=UTC)


async def test_scheduling_broadcast_shows_the_time_and_waits_for_the_worker(monkeypatch):
    kick_worker = AsyncMock()
    monkeypatch.setattr(
        "src.telegram.routers.dashboard.broadcast.tobevpn.kick_push_worker", kick_worker
    )
    monkeypatch.setattr(
        "src.telegram.routers.dashboard.broadcast.tobevpn.datetime_now",
        lambda: datetime(2026, 12, 5, tzinfo=UTC),
    )
    config = SimpleNamespace(
        tobevpn=SimpleNamespace(is_enabled=True, fcm_service_account_json=SecretStr("test"))
    )
    translator = SimpleNamespace(get=lambda key, **kwargs: key)
    notifications = SimpleNamespace(publish=AsyncMock(return_value=True))
    uow = SimpleNamespace(commit=AsyncMock())
    dependencies = {
        AppConfig: config,
        TranslatorRunner: translator,
        ToBeVpnNotificationDao: notifications,
        UnitOfWork: uow,
    }
    manager = SimpleNamespace(
        dialog_data={"tobevpn": {"id": str(uuid4()), "title": "Title", "body": "Body"}},
        switch_to=AsyncMock(),
        is_preview=lambda: False,
        middleware_data={
            USER_KEY: UserDto(id=1, telegram_id=1, name="Admin", role=Role.OWNER),
            CONFIG_KEY: config,
            CONTAINER_KEY: SimpleNamespace(
                get=AsyncMock(side_effect=lambda dependency, **kwargs: dependencies[dependency])
            ),
        },
    )
    manager.middleware_data["dialog_manager"] = manager
    await select_audience(None, tobevpn_audience.keyboard.find(TELEGRAM_LINKED_BUTTON), manager)
    manager.switch_to.reset_mock()
    message = SimpleNamespace(text="32.12.2026 10:00", answer=AsyncMock())
    await enter_schedule(message, None, manager)
    message.answer.assert_awaited_once_with("msg-tobevpn-broadcast-schedule-invalid")
    message.answer.reset_mock()
    message.text = "04.12.2026 10:00"
    await enter_schedule(message, None, manager)
    message.answer.assert_awaited_once_with("msg-tobevpn-broadcast-schedule-past")
    manager.switch_to.assert_not_awaited()

    message.text = "01.01.2027 10:00"
    await enter_schedule(message, None, manager)
    manager.switch_to.assert_awaited_once_with(
        DashboardBroadcast.TOBEVPN_PREVIEW, show_mode=ShowMode.DELETE_AND_SEND
    )
    dialog = SimpleNamespace(load_data=AsyncMock(return_value={}))
    preview = await tobevpn_confirm.load_data(dialog, manager)
    assert preview["has_schedule"] is True
    assert preview["scheduled_at"] == "01.01.2027 10:00 UTC+07:00"
    buttons = await tobevpn_confirm.keyboard.render_keyboard(preview, manager)
    assert any(button.callback_data == "clear_schedule" for row in buttons for button in row)

    await publish_tobevpn(None, None, manager)
    draft = notifications.publish.await_args.args[0]
    assert draft.telegram_linked_only is True
    assert draft.scheduled_at == datetime(2027, 1, 1, 3, tzinfo=UTC)
    assert notifications.publish.await_args.kwargs == {"queue_push": True}
    uow.commit.assert_awaited_once()
    kick_worker.assert_not_awaited()
    assert manager.switch_to.await_args.args == (DashboardBroadcast.TOBEVPN_PUBLISHED,)


@pytest.mark.parametrize(
    ("button", "action"),
    [(None, None), ("plans", "plans"), ("channel", "url"), ("year_summary", "year_summary")],
)
async def test_notification_details_use_a_generic_url_action_for_external_buttons(button, action):
    item = SimpleNamespace(
        id=uuid4(), title="Title", body="Body", published_at=datetime.now(UTC), action=button
    )
    notifications = SimpleNamespace(get_visible=AsyncMock(return_value=(item, None)))
    reader = NotificationReader(key="u:1", user_id=1, is_guest=False)
    response = await get_notification.__dishka_orig_func__(
        item.id, reader, notifications, Response()
    )

    result = response.model_dump(exclude_unset=True)
    assert result["success"] is True
    assert result["data"]["action"] == action
    assert result["data"]["read_at"] is None
    if action == "url":
        assert result["data"]["action_url"] == "https://t.me/meow_meow_vpn"
        assert result["data"]["action_label"] == "Перейти в канал"
    else:
        assert "action_url" not in result["data"]
        assert "action_label" not in result["data"]


@pytest.mark.parametrize("scheduled", [False, True])
async def test_broadcast_history_opens_tobevpn_and_telegram_entries(scheduled):
    now = datetime.now(UTC)
    published_at = now + timedelta(days=1) if scheduled else now
    publication_id, task_id = uuid4(), uuid4()
    publication = SimpleNamespace(
        title="Title <test>",
        body="Body & details",
        published_at=published_at,
        is_public=False,
        guests_only=False,
        scheduled_delivery=(
            {
                "audience": BroadcastAudience.ALL.value,
                "is_public": True,
                "guests_only": False,
                "telegram_linked_only": False,
            }
            if scheduled
            else None
        ),
    )
    notifications = SimpleNamespace(
        list_published=AsyncMock(
            return_value=[(publication_id, publication.title, published_at, scheduled)]
        ),
        get_publication=AsyncMock(return_value=(publication, 2, 3)),
    )
    telegram = SimpleNamespace(get_all=AsyncMock(return_value=[]))
    translator = SimpleNamespace(get=lambda key, **kwargs: key)
    dependencies = {
        BroadcastDao: telegram,
        Notifier: SimpleNamespace(notify_user=AsyncMock()),
        ToBeVpnNotificationDao: notifications,
        TranslatorRunner: translator,
    }
    manager = SimpleNamespace(
        dialog_data={},
        is_preview=lambda: False,
        switch_to=AsyncMock(),
        middleware_data={
            USER_KEY: UserDto(id=1, telegram_id=1, name="Admin", role=Role.OWNER),
            CONTAINER_KEY: SimpleNamespace(
                get=AsyncMock(side_effect=lambda dependency, **kwargs: dependencies[dependency])
            ),
        },
    )
    manager.middleware_data["dialog_manager"] = manager
    dialog = SimpleNamespace(load_data=AsyncMock(side_effect=lambda manager: {}))
    await broadcast.process_callback(SimpleNamespace(data="list"), dialog, manager)
    manager.switch_to.assert_awaited_once_with(state=DashboardBroadcast.LIST)

    telegram.get_all.return_value = [
        SimpleNamespace(
            task_id=task_id, status=BroadcastStatus.COMPLETED, created_at=now - timedelta(days=1)
        )
    ]
    data = await broadcast_list.load_data(dialog, manager)
    picker = broadcast_list.keyboard.find("broadcast")
    assert picker is not None
    buttons = [button for row in await picker.render_keyboard(data, manager) for button in row]
    assert [button.text for button in buttons] == [
        "btn-tobevpn-broadcast.scheduled-title" if scheduled else "btn-tobevpn-broadcast.title",
        "btn-broadcast.title",
    ]
    await broadcast_list.process_callback(
        SimpleNamespace(data=buttons[0].callback_data), dialog, manager
    )
    manager.switch_to.assert_awaited_with(state=DashboardBroadcast.TOBEVPN_VIEW)
    view = await tobevpn_view.load_data(dialog, manager)
    notifications.get_publication.assert_awaited_once_with(publication_id)
    assert view["is_scheduled"] is scheduled
    assert view["is_public"] is scheduled
    assert view["read_count"] == 2
    assert view["recipient_count"] == 3
    assert view["title"] == "Title &lt;test&gt;"
    assert view["body"] == "Body &amp; details"
    notifications.get_publication.return_value = None
    assert await tobevpn_view.load_data(dialog, manager) == {"publication_available": False}

    await broadcast_list.process_callback(
        SimpleNamespace(data=buttons[1].callback_data), dialog, manager
    )
    manager.switch_to.assert_awaited_with(state=DashboardBroadcast.VIEW)
    assert manager.dialog_data["task_id"] == task_id


@pytest.mark.parametrize(
    ("locale", "confirm_label"), [("ru", "✅ Да, удалить"), ("en", "✅ Yes, delete")]
)
async def test_tobevpn_delete_confirms_the_selected_publication_and_checks_permission(
    tmp_path, locale, confirm_label
):
    notification_id = uuid4()
    publication = SimpleNamespace(
        title="Release",
        body="Details",
        published_at=datetime.now(UTC),
        is_public=True,
        guests_only=False,
        scheduled_delivery=None,
    )
    notifications = SimpleNamespace(
        get_publication=AsyncMock(return_value=(publication, 0, 0)),
        delete_publication=AsyncMock(),
    )
    uow = SimpleNamespace(commit=AsyncMock())
    translations = LayeredFileStorage(tmp_path, ASSETS_DIR / "translations")
    i18n = TranslatorRunnerImpl(
        translations.get_translators_for_language(locale), RetortProvider().get_retort()
    )
    dependencies = {
        ToBeVpnNotificationDao: notifications,
        UnitOfWork: uow,
        TranslatorRunner: i18n,
    }
    owner = UserDto(id=1, telegram_id=1, name="Owner", role=Role.OWNER)
    manager = SimpleNamespace(
        dialog_data={"tobevpn_notification_id": str(notification_id)},
        is_preview=lambda: False,
        switch_to=AsyncMock(),
        middleware_data={
            USER_KEY: owner,
            CONTAINER_KEY: SimpleNamespace(
                get=AsyncMock(side_effect=lambda dependency, **kwargs: dependencies[dependency])
            ),
        },
    )
    manager.middleware_data["dialog_manager"] = manager
    dialog = SimpleNamespace(load_data=AsyncMock(side_effect=lambda manager: {}))
    await tobevpn_view.process_callback(SimpleNamespace(data="delete"), dialog, manager)
    manager.switch_to.assert_awaited_once_with(DashboardBroadcast.TOBEVPN_DELETE, show_mode=None)
    notifications.delete_publication.assert_not_awaited()

    confirm_data = await tobevpn_delete.load_data(dialog, manager)
    assert "<b>Release</b>" in await tobevpn_delete.render_text(confirm_data, manager)
    [[button], [cancel]] = await tobevpn_delete.keyboard.render_keyboard(confirm_data, manager)
    assert button.text == confirm_label
    assert button.callback_data == f"delete_confirm:{notification_id}"
    assert cancel.callback_data == "cancel"
    confirm = tobevpn_delete.keyboard.find("delete_confirm")
    assert confirm is not None

    stale = SimpleNamespace(data=f"delete_confirm:{uuid4()}")
    await tobevpn_delete.process_callback(stale, dialog, manager)
    manager.middleware_data[USER_KEY] = UserDto(
        id=2, telegram_id=2, name="Viewer", role=Role.PREVIEW
    )
    preview_data = await tobevpn_delete.load_data(dialog, manager)
    assert not await confirm.render_keyboard(preview_data, manager)
    callback = SimpleNamespace(data=button.callback_data, answer=AsyncMock())
    await tobevpn_delete.process_callback(callback, dialog, manager)
    notifications.delete_publication.assert_not_awaited()
    uow.commit.assert_not_awaited()

    manager.middleware_data[USER_KEY] = owner
    await tobevpn_delete.process_callback(callback, dialog, manager)
    notifications.delete_publication.assert_awaited_once_with(notification_id)
    uow.commit.assert_awaited_once()
    manager.switch_to.assert_awaited_with(DashboardBroadcast.LIST)
    callback.answer.assert_awaited_once_with(i18n.get("msg-tobevpn-broadcast-deleted"))


async def test_a_linked_device_reads_notifications_for_its_account():
    session_id = uuid4()
    users = SimpleNamespace(
        get_by_telegram_id=AsyncMock(return_value=SimpleNamespace(id=7, is_blocked=False))
    )
    auth = DeviceAuthContext(device_id="phone", session_id=session_id, telegram_id=123)
    resolve_reader = notification_reader.__dishka_orig_func__

    account_reader = NotificationReader(key="u:7", user_id=7, is_guest=False)
    assert await resolve_reader(auth, users) == account_reader
    users.get_by_telegram_id.assert_awaited_once_with(123)

    auth.verified_telegram_id = 456
    users.get_by_telegram_id.reset_mock()
    assert await resolve_reader(auth, users) == account_reader
    users.get_by_telegram_id.assert_awaited_once_with(123)

    auth.telegram_id = None
    auth.panel_user_id = 42
    users.get_by_telegram_id.reset_mock()
    assert await resolve_reader(auth, users) == NotificationReader(
        key=f"s:{session_id}", user_id=None, is_guest=True
    )
    users.get_by_telegram_id.assert_not_awaited()


async def test_existing_auth_token_cannot_move_to_new_session_for_same_device():
    token = AuthTokenDto(device_id="phone", token="existing", device_session_id=uuid4())
    tokens = SimpleNamespace(get_by_token=AsyncMock(return_value=token), create=AsyncMock())
    with pytest.raises(HTTPException) as error:
        await _create_auth_token(
            AuthRequest(auth_token=token.token),
            DeviceAuthContext(device_id="phone", session_id=uuid4()),
            SimpleNamespace(),
            tokens,
            SimpleNamespace(),
            SimpleNamespace(),
        )
    assert error.value.status_code == 403
    tokens.create.assert_not_awaited()


@pytest.mark.parametrize("action", [None, "plans", "channel", "year_summary"])
async def test_fcm_push_contains_preview_and_the_selected_year_summary_action(action):
    http = MagicMock()
    http.post.return_value.__aenter__.return_value = SimpleNamespace(status=200)
    fcm = FcmClient(
        http,
        FcmServiceAccount(
            project_id="tobevpn-test",
            client_email="push@example.com",
            private_key=SecretStr("unused"),
        ),
    )
    fcm._access_token = AsyncMock(return_value="test-access-token")
    row = (
        1,
        1,
        "phone",
        uuid4(),
        uuid4(),
        "Service notice",
        "x" * 300,
        action,
        datetime.now(UTC),
        "test-firebase-token",
    )
    session = SimpleNamespace(
        scalars=AsyncMock(return_value=[1]),
        execute=AsyncMock(return_value=SimpleNamespace(tuples=lambda: [row])),
    )
    deliveries, discarded, _ = await ToBeVpnNotificationDao(session).claim_push(limit=1)
    assert not discarded
    [delivery] = deliveries
    selected_columns = session.execute.await_args.args[0].selected_columns
    assert "action" in selected_columns.keys()
    assert delivery.action == action

    assert (await fcm.send(delivery)).delivered
    call = http.post.call_args
    assert call.args == ("https://fcm.googleapis.com/v1/projects/tobevpn-test/messages:send",)
    message = call.kwargs["json"]["message"]
    assert message["notification"] == {"title": delivery.title, "body": "x" * 180}
    expected_data = {"notification_id": str(delivery.notification_id)}
    if action == "year_summary":
        expected_data["action"] = "year_summary"
    assert message["data"] == expected_data
    assert message["android"]["notification"] == {
        "channel_id": "tobevpn_announcements",
        "tag": str(delivery.notification_id),
    }


async def test_concurrent_pushes_share_oauth_backoff_when_firebase_is_unavailable():
    account = FcmServiceAccount(
        project_id="tobevpn-test",
        client_email="push@example.com",
        private_key=SecretStr("unused"),
    )
    fcm = FcmClient(MagicMock(), account)
    fcm._exchange_credentials = AsyncMock(side_effect=TimeoutError)

    results = await asyncio.gather(*(fcm._access_token(account) for _ in range(16)))
    assert results == [None] * 16
    fcm._exchange_credentials.assert_awaited_once_with(account)

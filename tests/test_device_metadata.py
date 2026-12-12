from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from remnapy.enums import TrafficLimitStrategy

from src.application.dto import SettingsDto, TelegramUserDto, UserDto
from src.application.use_cases.remnawave.commands.rename_device import (
    DeviceUnavailableError,
    RenameDevice,
    RenameDeviceDto,
)
from src.application.use_cases.remnawave.commands.synchronization import (
    PanelSyncOutcome,
    SyncAllUsersFromPanel,
    SyncRemnaUser,
    SyncRemnaUserDto,
)
from src.core.enums import Locale, SubscriptionStatus
from src.telegram.routers.menu.getters import device_details_getter, devices_getter
from src.telegram.utils import telegram_local_time
from src.web.endpoints.devices import DeviceAuthContext, get_devices
from src.web.endpoints.public.subscription import _to_device_response


def panel_user(*, panel_id=42, telegram_id=23, legacy_uuid=None, email=None):
    return SimpleNamespace(
        id=panel_id,
        uuid=legacy_uuid,
        telegram_id=telegram_id,
        email=email,
        status=SubscriptionStatus.ACTIVE,
        expire_at=datetime(2030, 1, 1, tzinfo=UTC),
        subscription_url="https://example.test/sub",
        traffic_limit_bytes=0,
        hwid_device_limit=3,
        traffic_limit_strategy=TrafficLimitStrategy.NO_RESET,
        tag=None,
        active_internal_squads=[],
        external_squad_uuid=None,
    )


def hwid_device():
    return SimpleNamespace(
        hwid="known-hwid",
        platform="Android",
        os_version="15",
        device_model="Pixel",
        user_agent="Happ/1.2",
        created_at=datetime(2026, 12, 4, 9, tzinfo=UTC),
        updated_at=datetime(2026, 12, 8, 10, tzinfo=UTC),
    )


async def test_device_names_require_current_owner_and_known_hwid():
    actor = UserDto(id=4, name="Owner")
    subscription = SimpleNamespace(id=12, panel_user_id=42, user_remna_id=None, is_active=True)
    dao = SimpleNamespace(
        get_current=AsyncMock(return_value=subscription), set_device_name=AsyncMock()
    )
    panel = SimpleNamespace(get_devices=AsyncMock(return_value=[hwid_device()]))
    uow = AsyncMock()
    service = RenameDevice(dao, panel, uow)

    with pytest.raises(DeviceUnavailableError):
        await service(actor, RenameDeviceDto("known-hwid", "Other", subscription_id=13))
    panel.get_devices.assert_not_awaited()
    with pytest.raises(DeviceUnavailableError):
        await service(actor, RenameDeviceDto("unknown-hwid", "Other"))
    dao.set_device_name.assert_not_awaited()

    await service(actor, RenameDeviceDto("known-hwid", " \u200bMy  phone ", subscription_id=12))
    dao.set_device_name.assert_awaited_once_with(12, "known-hwid", "My phone")
    await service(actor, RenameDeviceDto("known-hwid", None))
    dao.set_device_name.assert_awaited_with(12, "known-hwid", None)
    uow.commit.assert_awaited()
    with pytest.raises(ValueError, match="too long"):
        await service(actor, RenameDeviceDto("known-hwid", "x" * 33))


async def test_tobevpn_only_exposes_names_for_the_matching_current_subscription():
    device = hwid_device()
    panel = SimpleNamespace(
        get_users_by_telegram_id=AsyncMock(return_value=[panel_user()]),
        get_devices=AsyncMock(return_value=[device]),
    )
    owner = UserDto(id=7, name="Owner", telegram_id=23)
    current = SimpleNamespace(id=12, panel_user_id=42, user_remna_id=None)
    subscriptions = SimpleNamespace(
        get_current=AsyncMock(return_value=current),
        get_device_names=AsyncMock(return_value={device.hwid: "Phone"}),
    )
    users = SimpleNamespace(get_by_telegram_id=AsyncMock(return_value=owner))
    get_hwid = get_devices.__dishka_orig_func__
    auth = DeviceAuthContext(telegram_id=23)

    result = await get_hwid(auth, users, subscriptions, telegram_id=None, remnawave=panel)
    row = result["data"]["devices"][0]
    assert row["device_id"] == device.hwid
    assert row["device_name"] == "Phone" and row["device_model"] == device.device_model
    assert row["created_at"] == device.created_at and row["last_fetched_at"] == device.updated_at
    assert row["last_seen_at"] is None
    response = _to_device_response(device, "Phone")
    assert response.hwid == device.hwid and response.last_fetched_at == device.updated_at

    current.panel_user_id = 43
    subscriptions.get_device_names.reset_mock()
    result = await get_hwid(auth, users, subscriptions, telegram_id=None, remnawave=panel)
    assert result["data"]["devices"][0]["device_name"] == device.device_model
    subscriptions.get_device_names.assert_not_awaited()


async def test_telegram_device_details_escape_name_and_render_local_dates():
    device = hwid_device()
    manager = SimpleNamespace(dialog_data={})
    user = TelegramUserDto(id=7, telegram_id=23, name="Owner")
    subscription = SimpleNamespace(id=12, panel_user_id=42, user_remna_id=None, device_limit=3)
    dao = SimpleNamespace(
        get_current=AsyncMock(return_value=subscription),
        get_device_names=AsyncMock(return_value={device.hwid: "<Phone>"}),
    )
    settings = SettingsDto()
    settings.extra.device_single_reset.enabled = False
    settings_dao = SimpleNamespace(get=AsyncMock(return_value=settings))
    result = await devices_getter.__dishka_orig_func__(
        manager,
        user,
        SimpleNamespace(get=lambda key, **kwargs: key),
        dao,
        SimpleNamespace(get_devices=AsyncMock(return_value=[device])),
        settings_dao,
    )
    manager.dialog_data["selected_device"] = result["devices"][0]
    details = await device_details_getter.__dishka_orig_func__(manager, settings_dao)
    assert details["device_title"] == "&lt;Phone&gt;"
    assert f'unix="{int(device.created_at.timestamp())}"' in details["connected_at_local"]
    assert f'unix="{int(device.updated_at.timestamp())}"' in details["last_fetched_at_local"]
    assert not details["can_delete"]
    assert telegram_local_time(device.created_at.astimezone(timezone(timedelta(hours=7)))) == (
        telegram_local_time(device.created_at)
    )


async def test_panel_import_is_idempotent_and_preserves_a_known_legacy_uuid():
    state = SimpleNamespace(user=None, subscription=None)

    async def create_user(data):
        state.user = replace(data, id=7)
        return state.user

    async def create_subscription(data, user_id):
        state.subscription = replace(data, id=99, user_id=user_id)
        return state.subscription

    async def persist_code(*, persist, **kwargs):
        return await persist("unique-code")

    users = SimpleNamespace(
        get_by_remna_uuid=AsyncMock(
            side_effect=lambda ref: state.user if state.subscription else None
        ),
        get_by_telegram_id=AsyncMock(side_effect=lambda telegram_id: state.user),
        create=AsyncMock(side_effect=create_user),
    )
    subscriptions = SimpleNamespace(
        get_by_remna_id=AsyncMock(return_value=None),
        get_current=AsyncMock(side_effect=lambda *args, **kwargs: state.subscription),
        create=AsyncMock(side_effect=create_subscription),
        update=AsyncMock(),
    )
    uow = AsyncMock(persist_with_unique_code=AsyncMock(side_effect=persist_code))
    panel = SimpleNamespace(apply_sync=Mock(side_effect=lambda target, source: target))
    sync = SyncRemnaUser(
        uow, users, subscriptions, SimpleNamespace(default_locale=Locale.RU), panel, Mock()
    )
    legacy_uuid = uuid4()
    remote = panel_user(legacy_uuid=legacy_uuid)
    data = SyncRemnaUserDto(remote, creating=True)

    assert await sync.sync_with_outcome(data) == PanelSyncOutcome.ADDED_USER
    assert state.user.telegram_id == remote.telegram_id and not state.user.is_trial_available
    assert (
        state.subscription.user_remna_id == legacy_uuid and state.subscription.panel_user_id == 42
    )
    assert await sync.sync_with_outcome(data) == PanelSyncOutcome.UNCHANGED
    users.create.assert_awaited_once()
    subscriptions.create.assert_awaited_once()

    remote.uuid = None
    assert await sync.sync_with_outcome(data) == PanelSyncOutcome.UNCHANGED
    assert panel.apply_sync.call_args.args[1].uuid == legacy_uuid
    remote.id = 43
    subscriptions.update.reset_mock()
    assert await sync.sync_with_outcome(data) == PanelSyncOutcome.SKIPPED
    subscriptions.update.assert_not_awaited()


async def test_panel_import_skips_anonymous_blacklisted_and_email_conflicts():
    users = SimpleNamespace(
        get_by_remna_uuid=AsyncMock(return_value=None),
        get_by_telegram_id=AsyncMock(return_value=None),
        get_by_email=AsyncMock(return_value=UserDto(id=7, name="Existing")),
        create=AsyncMock(),
    )
    sync = SyncRemnaUser(
        AsyncMock(),
        users,
        AsyncMock(get_by_remna_id=AsyncMock(return_value=None)),
        SimpleNamespace(default_locale=Locale.RU),
        Mock(),
        Mock(),
    )
    for remote in (
        panel_user(telegram_id=None),
        panel_user(),
        panel_user(telegram_id=24, email="a@example.test"),
    ):
        result = await sync.sync_with_outcome(
            SyncRemnaUserDto(remote, creating=True, blocked_telegram_ids=frozenset({23}))
        )
        assert result == PanelSyncOutcome.SKIPPED
    users.get_by_email.assert_awaited_once_with("a@example.test")
    users.create.assert_not_awaited()


@pytest.mark.parametrize("create_missing", [True, False])
async def test_panel_batch_does_not_guess_between_multiple_accounts(create_missing):
    users = [
        panel_user(panel_id=42),
        panel_user(panel_id=43),
        panel_user(panel_id=44, telegram_id=24),
        panel_user(panel_id=45, telegram_id=None),
    ]
    outcome = SimpleNamespace(
        sync_with_outcome=AsyncMock(
            side_effect=[
                PanelSyncOutcome.SKIPPED,
                PanelSyncOutcome.UPDATED,
                PanelSyncOutcome.ADDED_USER if create_missing else PanelSyncOutcome.SKIPPED,
                PanelSyncOutcome.SKIPPED,
            ]
        )
    )
    sync = SyncAllUsersFromPanel(
        SimpleNamespace(get_all_users=AsyncMock(return_value=users)),
        SimpleNamespace(count=AsyncMock(return_value=0)),
        SimpleNamespace(get_fresh=AsyncMock(return_value=SettingsDto())),
        outcome,
    )
    result = await sync.system(create_missing)
    data = [call.args[0] for call in outcome.sync_with_outcome.await_args_list]
    assert [entry.match_telegram for entry in data] == [False, False, True, False]
    assert [entry.creating for entry in data] == [False, False, create_missing, False]
    assert result["updated"] == 1
    assert result["added_users"] == int(create_missing)
    assert result["skipped"] == 3 - int(create_missing)

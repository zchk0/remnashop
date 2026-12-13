from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fakeredis.aioredis import FakeRedis
from pydantic import SecretStr
from remnapy.enums import TrafficLimitStrategy

from src.application.dto import (
    PlanDto,
    PlanDurationDto,
    PlanPriceDto,
    PlanSnapshotDto,
    SettingsDto,
    SubscriptionDto,
    UserDto,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services.expiry import ExpiryService, apply_expiry, expiry_action
from src.application.services.remnawave import RemnaWebhookService
from src.application.services.terms import (
    apply_exact_extension,
    leave_grace,
    renewal_term,
    term_end,
)
from src.application.services.traffic import get_subscription_traffic_reset_at
from src.application.use_cases.remnawave.commands.synchronization import SyncRemnaUser
from src.application.use_cases.settings.commands.extra import set_expiry_options
from src.application.use_cases.subscription.commands.management import (
    ChannelMemberEventDto,
    DisableTrialSubscription,
    EnableTrialSubscription,
)
from src.core.enums import Currency
from src.core.enums import SubscriptionStatus as Status
from src.core.utils.time import datetime_now
from src.infrastructure.services.remnawave import RemnawaveImpl

NOW = datetime(2027, 2, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def subscription():
    return SubscriptionDto(
        id=4,
        user_id=3,
        user_remna_id=uuid4(),
        created_at=NOW - 32 * DAY,
        expire_at=NOW - timedelta(hours=2),
        traffic_limit=100,
        device_limit=1,
        traffic_limit_strategy=TrafficLimitStrategy.NO_RESET,
        url="https://example.test",
        plan_snapshot=PlanSnapshotDto.from_plan(PlanDto(id=2, name="VPN"), 30),
    )


def dependencies(paid=True):
    plan = PlanDto(
        id=2,
        is_active=True,
        durations=[
            PlanDurationDto(
                days=30, prices=[PlanPriceDto(currency=Currency.RUB, price=Decimal(100))]
            )
        ],
    )
    remote = SimpleNamespace(expire_at=subscription().expire_at, status=Status.EXPIRED)
    return (
        AsyncMock(get_user_by_uuid=AsyncMock(return_value=remote)),
        AsyncMock(get_by_id=AsyncMock(return_value=plan)),
        AsyncMock(has_paid_subscription=AsyncMock(return_value=paid)),
    )


@pytest.mark.parametrize("day", [28, 29, 30, 31])
def test_calendar_anchor_survives_february(day):
    jan = datetime(2027, 1, day, 13, 45, tzinfo=UTC)
    feb, anchor = term_end(jan, 30)
    assert feb == jan.replace(month=2, day=28)
    assert term_end(feb, 30, anchor) == (jan.replace(month=3), day)
    assert term_end(feb + DAY, 30, anchor)[1] == 1
    assert term_end(jan, 7) == (jan + 7 * DAY, None)


def test_leap_year_and_unlimited():
    leap = datetime(2028, 2, 29, tzinfo=UTC)
    end, anchor = term_end(leap, 365)
    assert end.day == 28 and anchor == 29
    assert term_end(end, 1095, anchor)[0].day == 29
    assert term_end(leap, 0)[0].day == 28


async def test_missed_webhook_grace_end_warning_disable_and_paid_renewal():
    sub = subscription()
    paid_end = sub.expire_at
    cfg = ExtraSettingsDto(grace_enabled=True, expiry_disable_enabled=True)
    panel, plans, orders = dependencies()

    async def run(now):
        return await apply_expiry(sub, cfg, now, panel, plans, orders)

    assert await run(NOW) == "enter"
    assert sub.expire_at == paid_end and sub.access_until == NOW + 3 * DAY
    panel.drop_connections.assert_awaited_once_with(sub.user_remna_id)
    assert await run(NOW) is None
    assert renewal_term(sub, NOW, 30, paid=True)[0] == paid_end
    assert renewal_term(sub, NOW, 30, paid=False)[0] == NOW
    assert renewal_term(sub, NOW + 2 * DAY, 1, paid=True)[0] == NOW + 2 * DAY
    panel.get_user_by_uuid.return_value.expire_at = sub.grace_until
    cfg.grace_enabled = False
    assert await run(NOW + 3 * DAY) == "end"
    cfg.grace_enabled = True
    assert sub.expire_at == paid_end and sub.status == Status.EXPIRED
    assert await run(NOW + 7 * DAY) is None
    assert await run(NOW + 8 * DAY) == "warn"
    assert await run(NOW + 9 * DAY) is None
    assert await run(NOW + 10 * DAY) == "disable"
    assert await run(NOW + 11 * DAY) is None
    panel.disable_user.assert_awaited_once()
    leave_grace(sub)
    assert sub.status == Status.ACTIVE and not sub.expiry_disabled_at


async def test_no_grace_for_free_trials_manual_disable_or_old_expiry():
    cfg = ExtraSettingsDto(grace_enabled=True)
    sub = subscription()
    deps = dependencies(False)
    assert not await apply_expiry(sub, cfg, NOW, *deps)
    deps[0].set_grace_access.assert_not_awaited()
    sub.is_trial = True
    assert expiry_action(sub, cfg, NOW) is None
    sub.is_trial = False
    sub.status = Status.DISABLED
    assert expiry_action(sub, cfg, NOW) is None
    leave_grace(sub)
    assert sub.status == Status.DISABLED
    sub.status = Status.ACTIVE
    assert expiry_action(sub, cfg, sub.expire_at + DAY) is None


async def test_renewal_in_panel_wins_over_pending_disable():
    cfg = ExtraSettingsDto(expiry_disable_enabled=True)
    sub = subscription()
    panel, plans, orders = dependencies()
    panel.get_user_by_uuid.return_value.expire_at = NOW + 20 * DAY
    assert not await apply_expiry(sub, cfg, NOW + 9 * DAY, panel, plans, orders)
    panel.disable_user.assert_not_awaited()


async def test_grace_timeout_reconciles_exact_expiry_only():
    cfg = ExtraSettingsDto(grace_enabled=True)
    sub = subscription()
    panel, plans, orders = dependencies()
    panel.set_grace_access.side_effect = TimeoutError
    panel.get_user_by_uuid.side_effect = [
        panel.get_user_by_uuid.return_value,
        SimpleNamespace(expire_at=NOW + 3 * DAY),
    ]
    assert await apply_expiry(sub, cfg, NOW, panel, plans, orders) == "enter"
    panel.set_grace_access.assert_awaited_once()


async def test_sync_preserves_paid_limits_and_bonus_restores_them():
    sub = subscription()
    sub.grace_until = NOW + 3 * DAY
    sync = SyncRemnaUser.__new__(SyncRemnaUser)
    sync.remnawave = Mock()
    source = SimpleNamespace(status=Status.ACTIVE, expire_at=sub.grace_until)
    await sync._update_subscription(sub, source)
    sync.remnawave.apply_sync.assert_not_called()
    panel = AsyncMock()
    await apply_exact_extension(panel, sub, NOW + 30 * DAY)
    assert sub.expire_at == NOW + 30 * DAY and sub.grace_until is None
    panel.update_user_subscription.assert_awaited_once()
    assert not await sync._update_subscription(sub, source)


async def test_v2_grace_patch_preserves_profile_on_end():
    service = RemnawaveImpl(Mock())
    service._patch_user = AsyncMock()
    sub = subscription()
    sub.grace_until = NOW + 3 * DAY
    await service.set_grace_access(sub, ExtraSettingsDto(grace_traffic_mb=84))
    patch = service._patch_user.await_args.args[0]
    assert patch.expire_at == sub.grace_until and patch.traffic_limit_bytes == 84 * 1024**2
    await service.set_grace_access(sub, None)
    restored = service._patch_user.await_args.args[0].model_dump(exclude_unset=True)
    assert "expire_at" not in restored and "status" not in restored
    assert restored["traffic_limit_bytes"] == 100 * 1024**3


@pytest.mark.parametrize("free", [True, False, None])
async def test_channel_pause_rejoin_revoke_and_bot_block(free):
    sub = subscription()
    sub.is_trial = True
    sub.free_trial = free
    sub.expire_at = datetime_now() + DAY
    user = UserDto(id=3, name="Tester", telegram_id=222)
    config = SettingsDto()
    config.extra.trial_channel_guard = True
    config.requirements.channel_required = True
    config.requirements.channel_id = -100123
    config.requirements.channel_link = SecretStr("https://t.me/+example")
    dao = AsyncMock(get_current=AsyncMock(return_value=sub))
    panel = AsyncMock()
    args = (
        AsyncMock(),
        AsyncMock(get=AsyncMock(return_value=config)),
        AsyncMock(get_by_telegram_id=AsyncMock(return_value=user)),
        dao,
        panel,
    )
    disable = DisableTrialSubscription(*args)
    enable = EnableTrialSubscription(*args)
    event = ChannelMemberEventDto(222, -100123)
    assert await disable._execute(user, ChannelMemberEventDto(222, 99)) is None
    await disable._execute(user, event)
    if free is True:
        assert sub.disabled_by_channel_leave and sub.status == Status.DISABLED
        assert await enable._execute(user, event) == user
        assert sub.status == Status.ACTIVE
        config.extra.revoke_trial_on_channel_leave = True
        await disable._execute(user, event)
        assert not sub.disabled_by_channel_leave and sub.status == Status.DISABLED
        assert not await enable._execute(user, event)
        sub.status = Status.ACTIVE
        sub.expire_at = datetime_now() + DAY
        sub.free_trial = True
    config.extra.revoke_trial_on_bot_block = True
    await disable.on_bot_block(3)
    if free is True:
        assert sub.status == Status.DISABLED and not sub.disabled_by_channel_leave
    else:
        panel.disable_user.assert_not_awaited()


async def test_rolling_reset_uses_stored_panel_creation_during_outage():
    sub = subscription()
    sub.traffic_limit_strategy = TrafficLimitStrategy.MONTH_ROLLING
    sub.expire_at = datetime_now() + 60 * DAY
    sub.panel_created_at = datetime(2020, 1, 13, tzinfo=UTC)
    result = await get_subscription_traffic_reset_at(
        sub, AsyncMock(get_user_by_uuid=AsyncMock(side_effect=TimeoutError))
    )
    assert result.day == 13


def test_expiry_setting_validation():
    cfg = ExtraSettingsDto()
    assert not cfg.grace_enabled and not cfg.expiry_disable_enabled
    set_expiry_options(cfg, "1 10 0 300")
    assert cfg.grace_traffic_mb == 300 and cfg.expiry_disable_warn_days == 0
    for invalid in ("0 2 1 4", "2 2 2 1", "2 2 1 -1", "tag <bad>", "squads bad", "reset bad"):
        with pytest.raises(ValueError):
            set_expiry_options(cfg, invalid)


async def test_torrent_reports_per_profile_ignore_ip_and_node():
    service = RemnaWebhookService.__new__(RemnaWebhookService)
    service.redis = FakeRedis(decode_responses=True)
    service.event_bus = AsyncMock()
    service.user_dao = AsyncMock(get_by_telegram_id=AsyncMock(return_value=None))
    data = Mock()
    data.user.uuid = uuid4()
    data.user.telegram_id = 123
    data.report.action_report.block_duration = 10
    data.report.action_report.will_unblock_at = NOW
    await service.handle_torrent_blocker_event(data)
    data.node.name = "another"
    data.report.action_report.ip = "127.0.0.2"
    await service.handle_torrent_blocker_event(data)
    assert service.event_bus.publish.await_count == 1
    data.user.uuid = uuid4()
    await service.handle_torrent_blocker_event(data)
    assert service.event_bus.publish.await_count == 2
    await service.redis.aclose()


async def test_worker_rechecks_locked_row_after_renewal_and_skips_stale_action():
    renewed = subscription()
    renewed.expire_at = datetime_now() + DAY
    cfg = SettingsDto()
    cfg.extra.expiry_disable_enabled = True
    panel, plans, orders = dependencies()
    dao = AsyncMock(lock_owned=AsyncMock(return_value=renewed))
    uow = AsyncMock()
    service = ExpiryService(
        dao,
        AsyncMock(),
        orders,
        plans,
        panel,
        AsyncMock(),
        uow,
        AsyncMock(get_fresh=AsyncMock(return_value=cfg)),
    )
    assert await service.check(3, 4)
    dao.lock_owned.assert_awaited_once_with(3, 4)
    panel.get_user_by_uuid.assert_not_awaited()
    panel.disable_user.assert_not_awaited()
    uow.commit.assert_awaited_once()

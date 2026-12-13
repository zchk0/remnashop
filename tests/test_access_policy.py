import importlib
import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from aiogram import Dispatcher
from aiogram.types import CallbackQuery, Message
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.application.common.dao import SettingsDao, UserDao
from src.application.common.delivery import Delivery
from src.application.dto import AdLinkDto, BlacklistSourceDto, SettingsDto, TempUserDto, UserDto
from src.application.services.blacklist import BlacklistSubscriptions
from src.application.use_cases.access.queries.availability import CheckAccess, CheckAccessDto
from src.application.use_cases.ad_link.queries.validate import ValidateAdLinkCode
from src.application.use_cases.auth.commands.login import LoginEmailUser
from src.application.use_cases.auth.commands.telegram import (
    TelegramAuthData,
    _get_or_create_telegram_user,
)
from src.application.use_cases.blacklist.commands.sources import SyncBlacklistSources
from src.application.use_cases.user.commands.web_registration import (
    RegisterWebUser,
    RegisterWebUserDto,
)
from src.core.config import AppConfig
from src.core.constants import CONTAINER_KEY
from src.core.enums import AccessMode, SubscriptionStatus
from src.core.enums import BlacklistSubscriptionAction as Action
from src.core.utils.time import datetime_now
from src.infrastructure.database.dao.user import UserDaoImpl
from src.infrastructure.di.providers.retort import RetortProvider
from src.telegram.middlewares.access import AccessMiddleware
from src.telegram.middlewares.user import UserMiddleware
from src.web.app import get_app
from src.web.endpoints import devices
from src.web.endpoints.public._common import generate_access_token
from src.web.endpoints.public.subscription import check_web_payments


async def test_bot_payment_filter_and_returning_customer():
    users, settings, wait = AsyncMock(), AsyncMock(), AsyncMock()
    config = SettingsDto()
    settings.get.return_value = settings.get_fresh.return_value = config
    config.access.registration_allowed = False
    config.access.payments_allowed = False
    buyer = UserDto(name="Buyer", id=2, telegram_id=102)
    users.get_by_telegram_id.return_value = buyer
    wait.exists.return_value = False
    check = CheckAccess(users, settings, wait, AsyncMock())
    request = CheckAccessDto(TempUserDto(name="Buyer", telegram_id=102), False, False)
    assert await check.system(request)
    assert not await check.system(replace(request, is_payment_event=True))
    wait.add.assert_awaited_once_with(102)
    with pytest.raises(HTTPException, match="Payments are disabled"):
        await check_web_payments.__dishka_orig_func__(buyer, settings)
    config.access.payments_allowed = True
    await check_web_payments.__dishka_orig_func__(buyer, settings)
    assert await check.system(replace(request, is_payment_event=True))
    users.get_by_telegram_id.return_value = None
    assert not await check.system(replace(request, is_ad_link_event=True))
    middleware = AccessMiddleware()
    for data, expected in [("payment_new", True), ("check_payment", False), ("menu", False)]:
        assert middleware._is_payment_event(CallbackQuery.model_construct(data=data)) == expected


@pytest.mark.parametrize("bot,web", [(True, False), (False, True), (True, True), (False, False)])
async def test_invite_channel_and_referrer(bot, web):
    users, settings, links, uow, events = [AsyncMock() for _ in range(5)]
    config = SettingsDto()
    config.access.mode = AccessMode.INVITED
    settings.get_fresh.return_value = config
    links.get_by_code.return_value = AdLinkDto(
        id=4, code="summer", allow_bot=bot, allow_webcabinet=web
    )
    assert (await ValidateAdLinkCode(links).system("summer")) is bot
    register = RegisterWebUser(uow, users, Mock(), events, Mock(), settings, links)
    user = UserDto(name="New", id=3)
    uow.persist_with_unique_code.return_value = user
    data = RegisterWebUserDto(user, ad_code="summer")
    if web:
        registered = await register.system(data)
        assert registered.ad_link_id == 4
        assert registered.ad_link_channel == "WEBCABINET"
        assert events.publish.await_args.args[0].ad_link_code == "summer"
    else:
        with pytest.raises(HTTPException, match="invitation"):
            await register.system(data)
        uow.commit.assert_not_awaited()
    links.get_by_code.return_value.is_active = False
    assert not await ValidateAdLinkCode(links).system("summer")
    users.get_by_referral_code.return_value = UserDto(name="Blocked", is_blocked=True)
    with pytest.raises(HTTPException, match="invitation"):
        await register.system(replace(data, referral_code="blocked"))
    config.access.registration_allowed = False
    with pytest.raises(HTTPException, match="closed"):
        await register.system(data)


async def test_existing_web_login_and_blocked_registration():
    users, settings, uow, events = [AsyncMock() for _ in range(4)]
    config = SettingsDto()
    config.access.registration_allowed = False
    settings.get_fresh.return_value = config
    register = RegisterWebUser(uow, users, Mock(), events, Mock(), settings, Mock())
    user = UserDto(name="Existing", id=5, telegram_id=102)
    users.get_by_telegram_id.return_value = user
    auth = TelegramAuthData(102, "Existing", None, None, {})
    assert await _get_or_create_telegram_user(users, register, Mock(), auth) is user
    settings.get_fresh.assert_not_awaited()
    config.access.registration_allowed = True
    config.blacklist.blocked_ids = [102]
    uow.persist_with_unique_code.return_value = user
    with pytest.raises(HTTPException, match="blocked"):
        await register.system(RegisterWebUserDto(user))
    assert user.is_blocked
    events.publish.assert_awaited_once()


@pytest.mark.parametrize("existing", ["paid", "guest", None])
async def test_device_registration_gate_only_for_new_guests(monkeypatch, existing):
    settings, plans, links, panel, sdk = [AsyncMock() for _ in range(5)]
    config = SettingsDto()
    config.access.mode = AccessMode.INVITED
    settings.get_fresh.return_value = config
    links.get_by_device_id.return_value = (
        SimpleNamespace(
            telegram_id=100, panel_user_id=88, panel_user_uuid=None, anon_traffic_bytes=0
        )
        if existing == "paid"
        else None
    )
    lookup = AsyncMock(return_value=object() if existing == "guest" else None)
    monkeypatch.setattr(devices, "_get_anonymous_panel_user_by_device_id", lookup)
    monkeypatch.setattr(devices, "_ensure_panel_user_device_comment", AsyncMock())
    monkeypatch.setattr(devices, "_build_panel_user_data", Mock(return_value={"ok": True}))
    result = await devices.ensure_user.__dishka_orig_func__(
        devices.EnsureUserRequest(),
        devices.DeviceAuthContext(device_id="device"),
        Mock(),
        plans,
        links,
        panel,
        sdk,
        settings,
    )
    if existing:
        assert result["success"]
        settings.get_fresh.assert_not_awaited()
    else:
        assert not result["success"] and result["code"] == "REGISTRATION_INVITE_ONLY"
    plans.get_active_trial_plans.assert_not_awaited()
    sdk.users.create_user.assert_not_awaited()


@pytest.mark.parametrize("action", list(Action))
async def test_sources_stage_only_new_profiles_and_respect_unblock(action):
    config = SettingsDto()
    config.blacklist.sources = [BlacklistSourceDto(id=5, url="https://example.org/list")]
    config.blacklist.subscription_action = action
    config.blacklist.blocked_ids = [77]
    uow, users, settings, source, subs, queue, panel = [AsyncMock() for _ in range(7)]
    settings.get_fresh.return_value = config
    source.system.return_value = [102, 102, 88, 77]
    users.get_by_telegram_ids.return_value = [UserDto(id=2, name="A", telegram_id=102)]
    users.block_from_source.side_effect = [[2], []]

    def profile(id):
        return SimpleNamespace(
            id=id,
            panel_user_id=100 + id,
            user_remna_id=None,
            status=SubscriptionStatus.ACTIVE,
            disabled_by_channel_leave=True,
        )

    main, extra = profile(1), profile(2)
    subs.get_current.return_value = main
    subs.get_additional.return_value = [extra]
    sync = SyncBlacklistSources(uow, users, settings, source, subs, queue)
    first = await sync.system()
    assert first.blocked_users == 1 and first.blocked_ids == 1
    assert config.blacklist.blocked_ids == [77, 88]
    assert (await sync.system()).blocked_users == 0
    if action == Action.NONE:
        queue.stage.assert_not_awaited()
        queue.wake.assert_not_awaited()
        return
    assert queue.stage.await_count == 2
    queue.wake.assert_awaited_once()
    service = BlacklistSubscriptions(users, subs, settings, panel)
    for call in queue.stage.await_args_list:
        kind, key, uid, payload = call.args
        job = Delivery(kind, key, uid, 1, datetime_now(), payload)
        users.lock_source_block.return_value = False
        assert await service.apply(job) == "skipped"
        users.lock_source_block.return_value = True
        subs.lock_owned.return_value = main if payload["subscription_id"] == 1 else extra
        assert await service.apply(job) == "done"
    if action == Action.DELETE:
        users.clear_current_subscription.assert_awaited_once_with(2)
        assert panel.delete_user.await_count == 2
        assert main.status == extra.status == SubscriptionStatus.DELETED
    else:
        users.clear_current_subscription.assert_not_awaited()
        assert panel.disable_user.await_count == 2
        assert main.status == extra.status == SubscriptionStatus.DISABLED
        assert not extra.disabled_by_channel_leave


async def test_api_real_redis_limits_and_error_contract(monkeypatch):
    url = os.environ.get("TASKIQ_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TASKIQ_TEST_REDIS_URL to an isolated Redis")
    redis = Redis.from_url(url)
    secret = "x" * 32
    config = AppConfig.get().model_copy(
        update={"web_enabled": True, "jwt_secret": SecretStr(secret)}
    )
    app = get_app(config, Dispatcher())
    login = SimpleNamespace(
        system=AsyncMock(
            side_effect=HTTPException(
                401, "Invalid email or password", headers={"WWW-Authenticate": "Bearer"}
            )
        )
    )
    users, settings = AsyncMock(), AsyncMock()
    users.get_by_id.return_value = UserDto(id=5, name="Customer")
    config_data = SettingsDto()
    config_data.access.registration_allowed = False
    config_data.access.payments_allowed = False
    settings.get_fresh.return_value = config_data
    deps = {
        AppConfig: config,
        Redis: redis,
        LoginEmailUser: login,
        UserDao: users,
        SettingsDao: settings,
    }

    class Container:
        async def get(self, dep, component=""):
            return deps.get(dep, Mock())

    @app.middleware("http")
    async def supply(request, call_next):
        request.state.dishka_container = Container()
        return await call_next(request)

    monkeypatch.setattr("src.web.limits.time", lambda: 45)
    ip = uuid4().hex
    transport = httpx.ASGITransport(app=app, client=(ip, 1))
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="https://test/api/v1/public/"
        ) as client:
            body = {"email": "a@example.org", "password": "sensitive"}
            invalid = await client.post("auth/login", json={**body, "email": "sensitive"})
            assert invalid.status_code == 422 and invalid.json()["code"] == "REQUEST_INVALID"
            assert "sensitive" not in invalid.text
            for _ in range(10):
                response = await client.post("auth/login", json=body)
                assert (
                    response.status_code == 401 and response.json()["code"] == "INVALID_CREDENTIALS"
                )
                assert response.headers["WWW-Authenticate"] == "Bearer"
            limited = await client.post("auth/login", json=body)
            assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"
            assert limited.headers["Retry-After"] == "15"
            assert login.system.await_count == 10
            assert (await client.post("auth/register", json={})).status_code == 422
            await redis.set(f"remnashop:quota:0:global:ip:{ip}", 300, ex=60)
            client.cookies.set("access_token", "bad")
            assert (await client.get("auth/me")).status_code == 429
            client.cookies.clear()
            client.cookies.set("access_token", generate_access_token(5, secret)[0])
            assert (await client.get("auth/me")).status_code == 200
            for route in ("purchase", "trial/purchase", "extend"):
                denied = await client.post(f"subscription/{route}", json={})
                assert denied.status_code == 403 and denied.json()["code"] == "PAYMENTS_DISABLED"
    finally:
        await redis.aclose()


async def test_migration_protects_staff_and_invalidates_old_jobs_after_manual_block():
    dsn = os.environ.get("EARNING_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set EARNING_TEST_DATABASE_URL to an isolated PostgreSQL database")
    engine = create_async_engine(dsn)
    migration = importlib.import_module(
        "src.infrastructure.database.migrations.versions.0074_access_channels"
    )

    def migrate(sync):
        with Operations.context(MigrationContext.configure(sync)):
            migration.upgrade()
            migration.downgrade()
            migration.upgrade()

    try:
        async with engine.connect() as conn:
            schema = "access_" + uuid4().hex
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await conn.execute(text("CREATE TYPE user_role AS ENUM ('USER','ADMIN','OWNER')"))
            await conn.execute(
                text(
                    "CREATE TABLE users(id int primary key,telegram_id bigint, role user_role, "
                    "is_blocked boolean, updated_at timestamptz)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO users VALUES (1,101,'USER',false),(2,102,'ADMIN',false),"
                    "(3,103,'OWNER',false),(4,104,'USER',true)"
                )
            )
            await conn.execute(text("CREATE TABLE ad_links(id int primary key)"))
            await conn.execute(text("INSERT INTO ad_links VALUES (7)"))
            await conn.run_sync(migrate)
            assert await conn.scalar(
                text("SELECT allow_bot AND allow_webcabinet FROM ad_links WHERE id=7")
            )
            async with AsyncSession(conn) as session:
                provider = RetortProvider()
                retort = provider.get_retort()
                users = UserDaoImpl(
                    session, retort, provider.get_conversion_retort(retort, Mock()), Mock()
                )
                batch = uuid4()
                assert await users.block_from_source([101, 102, 103, 104], batch) == [1]
                assert await users.block_from_source([101], uuid4()) == []
                assert await users.lock_source_block(1, batch)
                await users.toggle_blocked_status(1)
                await users.toggle_blocked_status(1)
                assert not await users.lock_source_block(1, batch)
                await users.unblock_all()
                assert not await users.count_blocked()
    finally:
        await engine.dispose()


async def test_first_start_stops_after_registering_a_blacklisted_id():
    registered = UserDto(id=20, telegram_id=101, name="Blocked", is_blocked=True)
    service = SimpleNamespace(system=AsyncMock(return_value=registered))
    container = SimpleNamespace(get=AsyncMock(return_value=service))
    handler = AsyncMock()
    await UserMiddleware().middleware_logic(
        handler,
        Message.model_construct(text="/start"),
        {
            CONTAINER_KEY: container,
            "event_from_user": {"id": 101, "first_name": "Blocked", "is_bot": False},
        },
    )
    handler.assert_not_awaited()
    service.system.assert_awaited_once()

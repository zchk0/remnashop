import asyncio
import importlib
import os
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.application.common.delivery import Outbox
from src.application.dto import (
    PlanSnapshotDto,
    PriceDetailsDto,
    SubscriptionDto,
    TransactionDto,
    UserDto,
)
from src.application.services.notice import plan_details
from src.application.use_cases.gateways.commands.payment import ProcessPayment, ProcessPaymentDto
from src.application.use_cases.subscription.commands.purchase import PurchaseSubscription
from src.core.config import AppConfig
from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus
from src.core.utils.time import datetime_now
from src.infrastructure.database.dao.outbox import PostgresOutbox
from src.infrastructure.database.dao.transaction import TransactionDaoImpl
from src.infrastructure.database.models import EventLog, OutboxEntry, Transaction
from src.infrastructure.database.uow import UnitOfWorkImpl
from src.infrastructure.di import create_aiogram_container, create_taskiq_container
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.services.delivery import DeliveryWorker


@pytest.mark.parametrize("factory", [create_aiogram_container, create_taskiq_container])
async def test_delivery_is_bound_in_both_processes(factory):
    container = factory(AppConfig.get(), Mock())
    try:
        async with container() as request:
            assert await request.get(Outbox | None) is await request.get(PostgresOutbox)
    finally:
        await container.close()


@pytest.fixture
async def db():
    url = os.environ.get("EARNING_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set EARNING_TEST_DATABASE_URL to an isolated PostgreSQL database")
    schema = "delivery_" + uuid4().hex
    root = create_async_engine(url)
    async with root.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    rev = importlib.import_module(
        "src.infrastructure.database.migrations.versions.0073_event_outbox"
    )

    def migrate(sync):
        with Operations.context(MigrationContext.configure(sync)):
            rev.upgrade()
            rev.downgrade()
            rev.upgrade()

    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE users(id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO users VALUES (1)"))
            await conn.execute(
                text("CREATE TABLE referral_rewards(id int,payment_id uuid,is_issued boolean)")
            )
            await conn.run_sync(Transaction.__table__.create)
            await conn.run_sync(migrate)
        async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as session:
            yield session
    finally:
        await engine.dispose()
        async with root.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await root.dispose()


async def setup_purchase(db):
    retort = RetortProvider().get_retort()
    conversion = RetortProvider().get_conversion_retort(retort, Mock())
    dao = TransactionDaoImpl(db, retort, conversion, Mock())
    plan = replace(PlanSnapshotDto.test(), id=4, duration=30, is_trial=False, additional=False)
    order = await dao.create(
        TransactionDto(
            user_id=1,
            payment_id=uuid4(),
            plan_snapshot=plan,
            status=TransactionStatus.PENDING,
            purchase_type=PurchaseType.RENEW,
            pricing=PriceDetailsDto.test(),
            currency=Currency.RUB,
            gateway_type=PaymentGatewayType.VALUTIX,
        )
    )
    await db.commit()
    user = UserDto(id=1, name="Buyer", telegram_id=101)
    sub = SubscriptionDto(
        id=2,
        user_id=1,
        panel_user_id=3,
        traffic_limit=0,
        device_limit=2,
        traffic_limit_strategy=TrafficLimitStrategy.NO_RESET,
        url="https://example.org",
        plan_snapshot=plan,
        expire_at=datetime_now() + timedelta(days=5),
    )
    users = AsyncMock()
    users.get_by_id.return_value = user
    subs = AsyncMock()
    subs.get_current.return_value = sub
    subs.lock_owned.return_value = sub
    uow = UnitOfWorkImpl(db)
    outbox = PostgresOutbox(db)
    outbox.wake = AsyncMock()
    panel = AsyncMock()
    purchase = PurchaseSubscription(uow, users, subs, panel)
    rewards = AsyncMock()
    notifications = AsyncMock()
    process = ProcessPayment(
        uow,
        users,
        dao,
        subs,
        AsyncMock(),
        AsyncMock(),
        notifications,
        AsyncMock(),
        rewards,
        purchase,
        AsyncMock(),
        AsyncMock(),
        outbox,
    )
    worker = DeliveryWorker(db, outbox, users, dao, process, rewards, notifications, AsyncMock())
    command = ProcessPaymentDto(
        order.payment_id, TransactionStatus.COMPLETED, order.gateway_type, status_checked=True
    )
    return SimpleNamespace(
        order=order,
        dao=dao,
        command=command,
        outbox=outbox,
        panel=panel,
        notifications=notifications,
        rewards=rewards,
        process=process,
        worker=worker,
    )


async def statuses(db):
    return dict((await db.execute(select(OutboxEntry.kind, OutboxEntry.status))).tuples().all())


async def expire(db):
    await db.execute(update(OutboxEntry).values(due_at=datetime_now() - timedelta(seconds=1)))
    await db.commit()


async def test_crash_after_payment_commit_recovers_once_and_retries_only_notification(db):
    h = await setup_purchase(db)
    original = h.process._handle_success
    h.process._handle_success = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await h.process.system(h.command)
    assert await statuses(db) == {"issue": "pending"}
    h.process._handle_success = original
    await h.worker.sweep()
    assert await statuses(db) == {"issue": "done", "rewards": "pending", "purchase": "pending"}
    saved = await h.dao.get_by_payment_id(h.order.payment_id)
    assert saved.fulfilled_at and saved.issued_subscription_id == 2
    h.notifications.deliver_system_event.side_effect = [TimeoutError("do not store"), None]
    await h.worker.sweep()
    assert (await statuses(db))["purchase"] == "pending"
    assert (await statuses(db))["rewards"] == "done"
    await expire(db)
    await h.worker.sweep()
    await h.process.recover_issue(h.order.payment_id)
    assert not await h.process.system(h.command)
    assert set((await statuses(db)).values()) == {"done"}
    h.panel.update_user_subscription.assert_awaited_once()
    h.rewards.system.assert_awaited_once()
    assert h.notifications.deliver_system_event.await_count == 2
    reasons = (await db.scalars(select(EventLog.reason).where(EventLog.reason.is_not(None)))).all()
    assert reasons == ["TimeoutError"]


async def test_uncertain_panel_write_is_never_replayed(db):
    h = await setup_purchase(db)
    h.panel.update_user_subscription.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await h.process.system(h.command)
    await db.rollback()
    await expire(db)
    await h.worker.sweep()
    assert await statuses(db) == {"issue": "review"}
    await h.worker.sweep()
    h.panel.update_user_subscription.assert_awaited_once()
    h.rewards.system.assert_not_awaited()


async def test_refund_before_issue_skips_delivery(db):
    h = await setup_purchase(db)
    await h.dao.update_status(h.order.payment_id, TransactionStatus.REFUNDED)
    await h.outbox.stage("issue", h.order.payment_id, 1)
    await db.commit()
    await h.worker.sweep()
    assert await statuses(db) == {"issue": "skipped"}
    h.panel.update_user_subscription.assert_not_awaited()


async def test_rollback_concurrent_claim_and_stale_ack(db):
    box = PostgresOutbox(db)
    key = uuid4()
    await box.stage("trial", key, 1)
    await db.rollback()
    assert not await box.due()
    assert not await db.scalar(select(EventLog.id))
    for _ in range(2):
        await box.stage("trial", key, 1, plan_details(PlanSnapshotDto.test()))
    await db.commit()
    assert len(await box.due()) == 1
    old = await box.claim("trial", key)
    async with AsyncSession(db.bind) as second:
        assert not await PostgresOutbox(second).claim("trial", key)
    await db.commit()
    await expire(db)
    current = await box.claim("trial", key)
    await db.commit()
    with pytest.raises(RuntimeError):
        await box.finish(old, "done")
    await db.rollback()
    await box.finish(current, "done")
    await db.commit()
    assert await statuses(db) == {"trial": "done"}


async def test_exhausted_trials_remain_for_review(db):
    h = await setup_purchase(db)
    await h.outbox.stage("trial", uuid4(), 1, plan_details(h.order.plan_snapshot))
    await db.commit()
    h.notifications.deliver_system_event.side_effect = TimeoutError
    for _ in range(6):
        await expire(db)
        await h.worker.sweep()
    assert await statuses(db) == {"trial": "failed"}
    assert h.notifications.deliver_system_event.await_count == 5


async def test_recovery_never_renews_a_replacement_subscription(db):
    h = await setup_purchase(db)
    await h.dao.update_status(h.order.payment_id, TransactionStatus.COMPLETED)
    await h.outbox.stage("issue", h.order.payment_id, 1, {"subscription_id": 77})
    await db.commit()
    await h.worker.sweep()
    assert await statuses(db) == {"issue": "review"}
    h.panel.update_user_subscription.assert_not_awaited()

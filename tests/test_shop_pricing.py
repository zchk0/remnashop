import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.application.dto import (
    PlanDto,
    PlanDurationDto,
    PlanPriceDto,
    PlanSnapshotDto,
    SubscriptionDto,
    UserDto,
)
from src.application.dto.price_book import PriceBook, Sale
from src.application.services.price_book import (
    QuoteContext,
    Segment,
    paid_since,
    price_matrix,
    project_plan,
    remaining,
)
from src.application.services.pricing import PricingService
from src.application.use_cases.settings.commands.pricing import change_book
from src.application.use_cases.subscription.commands.purchase import (
    PurchaseSubscription,
    PurchaseSubscriptionDto,
)
from src.core.constants import UNLIMITED_EXPIRE_YEAR
from src.core.enums import Currency, PurchaseType
from src.core.exceptions import CheckoutPriceChangedError
from src.infrastructure.database.dao.pricing import loyalty_discount, sale_uses
from src.infrastructure.database.dao.user import UserDaoImpl
from src.infrastructure.di.providers.retort import RetortProvider

NOW = datetime(2027, 3, 31, tzinfo=UTC)
ZONE = ZoneInfo("UTC")
RUB = Currency.RUB
BUYER = UserDto(id=4, name="Test", personal_discount=10, purchase_discount=5)
PLAN = PlanDto(
    id=7,
    name="New",
    is_active=True,
    durations=[PlanDurationDto(days=30, prices=[PlanPriceDto(currency=RUB, price=Decimal(1000))])],
)


def setup_book(*lines):
    book = PriceBook()
    for line in ("rate USD 0.01 cent 99", "rate XTR 0.5 int -", *lines):
        book = change_book(book, line, ZONE)
    return book


def current():
    return SubscriptionDto(
        id=22,
        user_id=4,
        panel_user_id=99,
        traffic_limit=100,
        device_limit=1,
        traffic_limit_strategy=PLAN.traffic_limit_strategy,
        expire_at=NOW + timedelta(days=15),
        url="test",
        plan_snapshot=PlanSnapshotDto.from_plan(replace(PLAN, id=6), 30),
    )


def test_json_and_prices():
    book = setup_book(
        "base 7 30 301 XTR=155",
        "loyalty 2027-01-01 1 50=1 100=2",
        "sale 7 20 2027-01-01 - 1",
        "addon bonus devices 2 50 USD=1.99",
    )
    codec = RetortProvider().get_retort()
    assert codec.load(json.loads(json.dumps(codec.dump(book))), PriceBook) == book
    projected = project_plan(book, PLAN).durations[0]
    assert projected.get_price(Currency.USD) == Decimal("3.99")
    assert projected.get_price(Currency.XTR) == 155
    assert PLAN.durations[0].get_price(RUB) == 1000
    assert paid_since(book, NOW) == datetime(2027, 2, 28, tzinfo=UTC)
    assert paid_since(replace(book, counted_since=NOW), NOW) == NOW
    addon = book.addons["bonus"]
    assert price_matrix(book, addon.base, addon.overrides)[Currency.USD] == Decimal("1.99")
    assert price_matrix(book, Decimal(0), addon.overrides)[Currency.USD] == 0
    assert change_book(book, "base 7 30 off", ZONE).pins == {}


@pytest.mark.parametrize(
    "line",
    [
        "rate USD NaN cent -",
        "rate XTR 1 cent -",
        "rate RUB 2 int -",
        "base 7 30 10 RUB=1",
        "loyalty - 0 1=5",
        "loyalty - 1 10=10 20=5",
        "sale 7 5 - - 0",
        "sale 7 50 2027-01-01 2026-01-01 1",
        "markup 42 501",
        "addon foo devices 0 1",
    ],
)
def test_invalid_rules(line):
    with pytest.raises(ValueError):
        change_book(setup_book(), line, ZONE)


def test_sequential_sale_loyalty_and_markup():
    ctx = QuoteContext(setup_book(), PLAN, 20, 15, 10, None, {})
    service = PricingService(context=ctx)
    q = service.calculate_for_duration(BUYER, PLAN.durations[0], RUB)
    assert q.original_amount == 1100 and q.discount_source == "loyalty"
    assert q.final_amount == 748
    marked = service.apply_payment_markup(q, RUB, Decimal(10))
    assert marked.amount_for_plan == 748 and marked.final_amount == 822
    assert service.calculate(BUYER, Decimal(1000), RUB, False).final_amount == 880
    assert service.calculate(BUYER, Decimal(0), RUB).is_free
    assert (
        PricingService(context=replace(ctx, sale=100))
        .calculate(BUYER, Decimal(100), RUB)
        .discount_source
        == "none"
    )


def test_exhausted_sale_keeps_customer_discounts():
    sale = Sale(20, NOW, NOW + timedelta(days=1), 1)
    assert sale.active(NOW) == 20
    assert not sale.active(NOW + timedelta(days=1))
    assert not sale.active(NOW - timedelta(seconds=1))
    service = PricingService(
        context=QuoteContext(setup_book(), PLAN, sale.active(NOW, 1), 0, 0, None, {})
    )
    assert service.calculate(BUYER, Decimal(100), RUB).final_amount == 90
    assert (
        service.calculate(replace(BUYER, purchase_discount=25), Decimal(100), RUB).discount_source
        == "purchase"
    )


def test_credit_excludes_free_tail_and_duplicate_time():
    old = current()
    a = Segment(NOW - timedelta(days=15), 30, Decimal(600), RUB)
    old.expire_at += timedelta(days=15)
    assert remaining([a, a], old, NOW) == {RUB: 300}
    assert not remaining([a], replace(old, is_trial=True), NOW)
    old.expire_at -= timedelta(days=15)
    assert remaining([a], old, NOW, Decimal("0.25")) == {RUB: 150}
    ctx = QuoteContext(setup_book(), PLAN, 90, 0, 0, old, {Currency.USD: Decimal(3)})
    q = PricingService(context=ctx).calculate_for_duration(BUYER, PLAN.durations[0], RUB)
    assert q.credit_days == 9 and q.final_amount == 90 and q.credit_from == old.id
    old.expire_at = NOW.replace(year=UNLIMITED_EXPIRE_YEAR)
    q = PricingService(context=ctx).calculate(BUYER, Decimal(1000), RUB, days=0)
    assert q.change_credit == 300 and q.final_amount == 63


@pytest.mark.asyncio
async def test_credit_grant_and_addon_renewal(monkeypatch):
    monkeypatch.setattr(
        "src.application.use_cases.subscription.commands.purchase.datetime_now", lambda: NOW
    )
    old = current()
    old.addon_devices = 2
    old.addon_traffic = 50
    dao = AsyncMock()
    dao.lock_owned.return_value = old
    dao.create.return_value = replace(old, id=30)
    panel = AsyncMock()
    panel.update_user_subscription.return_value = SimpleNamespace(
        uuid=None,
        id=99,
        status="ACTIVE",
        expire_at=NOW + timedelta(days=39),
        subscription_url="test",
    )
    buyer = replace(BUYER)
    ctx = QuoteContext(setup_book(), PLAN, 0, 0, 0, old, {RUB: Decimal(300)})
    q = PricingService(context=ctx).calculate_for_duration(buyer, PLAN.durations[0], RUB)
    tx = SimpleNamespace(
        id=1,
        plan_snapshot=PlanSnapshotDto.from_plan(PLAN, 30),
        pricing=q,
        purchase_type=PurchaseType.CHANGE,
    )
    purchase = PurchaseSubscription(AsyncMock(), AsyncMock(), dao, panel)
    await purchase._execute(buyer, PurchaseSubscriptionDto(buyer, tx, old))
    assert panel.update_user_subscription.await_args.kwargs[
        "subscription"
    ].expire_at == NOW + timedelta(days=39)
    assert tx.issued_subscription_id == 30 and buyer.purchase_discount == 5
    tx.purchase_type = PurchaseType.RENEW
    tx.pricing = replace(q, credit_days=0, credit_from=None)
    await purchase._execute(buyer, PurchaseSubscriptionDto(buyer, tx, old))
    assert (old.traffic_limit, old.device_limit) == (150, 3)


@pytest.mark.asyncio
async def test_price_changed_rejected_before_provider():
    source = AsyncMock()
    source.lock.return_value = BUYER, PLAN
    ctx = QuoteContext(setup_book(), PLAN, 20, 0, 0, None, {})
    shown = PricingService(context=ctx).calculate_for_duration(BUYER, PLAN.durations[0], RUB)
    source.load.return_value = replace(ctx, sale=0)
    with pytest.raises(CheckoutPriceChangedError):
        await PricingService(source).validate(
            BUYER, PlanSnapshotDto.from_plan(PLAN, 30), PurchaseType.RENEW, RUB, shown
        )


@pytest.mark.asyncio
async def test_reservations_in_postgres():
    dsn = os.environ.get("EARNING_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set EARNING_TEST_DATABASE_URL for PostgreSQL integration tests")
    schema = "sales_" + uuid4().hex
    engine = create_async_engine(dsn, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text("CREATE TABLE users (id int primary key)"))
            await conn.execute(text("INSERT INTO users VALUES (4)"))
            await conn.execute(
                text(
                    "CREATE TYPE transaction_status AS ENUM "
                    "('PENDING','COMPLETED','REFUNDED','CANCELED')"
                )
            )
            await conn.execute(
                text("""CREATE TABLE transactions (id int,user_id int,plan_snapshot jsonb,
                pricing jsonb,status transaction_status,is_test bool,created_at timestamptz,
                paid_at timestamptz,
                issued_by int,paid_after_issue_at timestamptz,currency text)""")
            )
        sale = Sale(20, NOW - timedelta(days=1), limit=1)
        make = async_sessionmaker(engine)

        async def reserve(session):
            await UserDaoImpl.lock_for_update(SimpleNamespace(session=session), 4)
            return await sale_uses(session, 4, 7, sale, NOW)

        async with make() as a, make() as b:
            assert await reserve(a) == 0
            second = asyncio.create_task(reserve(b))
            await a.execute(
                text("""INSERT INTO transactions VALUES
                (1,4,'{"id": 7}','{"plan_discount_percent": 20,"final_amount": "120"}',
                 'PENDING',false,:now,:now,null,null,'RUB')"""),
                {"now": NOW},
            )
            await a.commit()
            assert await asyncio.wait_for(second, 5) == 1
            await b.rollback()
            book = setup_book("loyalty - - 100=15")
            for status, age, test, expected in [
                ("PENDING", 30, False, 0),
                ("COMPLETED", 60, False, 1),
                ("REFUNDED", 1, False, 0),
                ("CANCELED", 1, False, 0),
                ("COMPLETED", 1, True, 0),
            ]:
                await a.execute(
                    text("UPDATE transactions SET status=:status,created_at=:ts,is_test=:test"),
                    {"status": status, "ts": NOW - timedelta(minutes=age), "test": test},
                )
                assert await sale_uses(a, 4, 7, sale, NOW) == expected
                assert await sale_uses(a, 4, 7, replace(sale, starts=NOW), NOW) == 0
                assert await loyalty_discount(a, book, 4, NOW) == (15 if expected else 0)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()

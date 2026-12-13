import os
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from aiogram.types import Chat, Message
from fakeredis.aioredis import FakeRedis
from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.application.dto import (
    PlanSnapshotDto,
    PromocodeDto,
    ReferralRewardDto,
    SubscriptionDto,
    UserDto,
)
from src.application.use_cases.promocode.queries.validate import (
    ValidatePromocode,
    ValidatePromocodeDto,
)
from src.core.enums import (
    Deeplink,
    PromocodeAvailability,
    PromocodeRewardType,
    ReferralRewardType,
    SubscriptionStatus,
)
from src.core.exceptions import PromocodeNotAvailableError
from src.core.utils.time import datetime_now
from src.infrastructure.database.dao.promocode import PromocodeDaoImpl
from src.infrastructure.database.dao.referral import ReferralDaoImpl
from src.infrastructure.database.models import Referral, ReferralReward, Transaction
from src.infrastructure.database.models.referral import BonusWithdrawal
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.services.referral_days import ReferralDays, accepts_days
from src.telegram.middlewares._codes import remember_ad_offer
from src.telegram.routers.extra.goto import on_ad_offer, pending_ad_offer
from src.telegram.states import MainMenu, Subscription


def offer(**kwargs):
    return PromocodeDto(
        id=5,
        code="SAVE",
        reward=20,
        is_active=True,
        reward_type=PromocodeRewardType.PURCHASE_DISCOUNT,
        **kwargs,
    )


@pytest.mark.parametrize("paid", [0, 1, 2])
async def test_exactly_one_purchase(paid):
    code = offer(availability=PromocodeAvailability.ONE_PURCHASE)
    dao = AsyncMock()
    dao.get_by_code.return_value = code
    dao.get_activation_by_user.return_value = None
    dao.paid_purchases.return_value = paid
    validator = ValidatePromocode(dao, AsyncMock(), AsyncMock())
    user = UserDto(id=9, name="Buyer")
    data = ValidatePromocodeDto(code=code.code, user=user)
    if paid == 1:
        assert await validator(user, data) is code
    else:
        with pytest.raises(PromocodeNotAvailableError):
            await validator(user, data)
    dao.paid_purchases.assert_awaited_once_with(user.id)


async def test_private_and_prior_audiences_use_recipient_and_creation_date():
    recipient = UserDto(id=17, name="Recipient")
    dao = AsyncMock()
    validator = ValidatePromocode(dao, AsyncMock(), AsyncMock())
    code = offer(availability=PromocodeAvailability.ALLOWED, allowed_user_ids=[42])
    with pytest.raises(PromocodeNotAvailableError):
        await validator._check_availability(recipient, recipient, code)
    code.allowed_user_ids = [17]
    await validator._check_availability(recipient, recipient, code)
    code = offer(
        availability=PromocodeAvailability.EXISTING,
        prior_customers_only=True,
        created_at=datetime_now(),
    )
    dao.prior_customer.return_value = False
    with pytest.raises(PromocodeNotAvailableError):
        await validator._check_availability(recipient, recipient, code)
    dao.prior_customer.assert_awaited_once_with(17, code.created_at)


@pytest.mark.parametrize(
    "scenario", ["disabled", "web_only", "gift", "auto", "repeat", "replace", "changed"]
)
async def test_advertising_start_respects_confirmation_and_yearly_grants(scenario):
    code = offer(is_reusable=scenario == "repeat")
    if scenario == "gift":
        code.yearly_reward_key = "private"
    if scenario == "replace":
        code.reward_type = PromocodeRewardType.SUBSCRIPTION
    manager, links, promos, activate = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
    links.get_by_code.return_value = SimpleNamespace(
        id=1,
        code="abc",
        is_active=scenario != "disabled",
        allow_bot=scenario != "web_only",
        promocode_id=5,
    )
    promos.get_by_id.return_value = code
    await on_ad_offer.__dishka_orig_func__(
        Mock(),
        SimpleNamespace(args=Deeplink.ADVERTISING.with_underscore + "abc"),
        manager,
        UserDto(id=9, name="Buyer"),
        links,
        promos,
        AsyncMock(return_value=code),
        activate,
        AsyncMock(),
        AsyncMock(),
        expected_promo_id=8 if scenario == "changed" else None,
    )
    links.get_by_code.assert_awaited_once_with("abc")
    if scenario in ("repeat", "replace"):
        assert manager.start.await_args.args[0] == Subscription.PROMOCODE
        assert manager.start.await_args.kwargs["data"]["prefill_dto"]["ad_promo_id"] == 5
    else:
        assert manager.start.await_args.args[0] == MainMenu.MAIN
    if scenario == "auto":
        request = activate.await_args.args[1]
        assert request.auto_ad and request.ad_code == "abc" and request.ad_promo_id == 5
    else:
        activate.assert_not_awaited()


def target():
    return SubscriptionDto(
        id=7,
        user_id=9,
        panel_user_id=99,
        expire_at=datetime_now() + timedelta(days=5),
        traffic_limit=1,
        device_limit=1,
        traffic_limit_strategy=TrafficLimitStrategy.NO_RESET,
        url="https://example.org",
        plan_snapshot=replace(PlanSnapshotDto.test(), id=4),
    )


def test_withdrawal_plan_and_status_restrictions():
    sub = target()
    assert accepts_days(sub, [])
    assert not accepts_days(sub, [4])
    assert not accepts_days(replace(sub, is_trial=True), [])
    assert not accepts_days(replace(sub, status=SubscriptionStatus.DISABLED), [])
    assert not accepts_days(replace(sub, status=SubscriptionStatus.DELETED), [])


async def test_withdrawal_after_lost_response_uses_stored_target_without_extending_twice():
    sub = target()
    end = sub.expire_at + timedelta(days=3)
    panel = AsyncMock()
    panel.get_user_by_uuid.return_value = SimpleNamespace(expire_at=end, status="ACTIVE")
    session = AsyncMock()
    row = SimpleNamespace(
        user_id=9,
        subscription_id=7,
        days=3,
        completed_at=None,
        previous_expiry=sub.expire_at,
        target_expiry=end,
    )
    session.get.return_value = row
    subs = AsyncMock()
    subs.lock_owned.return_value = sub
    days = ReferralDays(session, AsyncMock(), subs, AsyncMock(), AsyncMock(), panel)
    key = uuid4()
    assert await days.redeem(9, 7, 3, key)
    assert await days.redeem(9, 7, 3, key)
    assert sub.expire_at == end
    panel.update_user_expire_at.assert_not_awaited()
    subs.update.assert_awaited_once()
    with pytest.raises(ValueError):
        await days.redeem(8, 7, 3, key)
    with pytest.raises(ValueError):
        await days.redeem(9, 7, 5, key)


async def test_exhausted_no_reset_plan_keeps_its_days():
    sub = target()
    panel = AsyncMock()
    panel.get_user_by_uuid.return_value = SimpleNamespace(
        expire_at=sub.expire_at,
        status="LIMITED",
        user_traffic=SimpleNamespace(used_traffic_bytes=1024**3),
    )
    days = ReferralDays(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), panel)
    with pytest.raises(ValueError, match="exhausted"):
        await days._check_panel(sub)


@pytest.fixture
async def referral_db():
    dsn = os.environ.get("EARNING_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set EARNING_TEST_DATABASE_URL to an isolated PostgreSQL database")
    engine = create_async_engine(dsn)
    try:
        # Keep the entire fixture, including its schema, in a rolled-back transaction.
        async with engine.connect() as conn:
            schema = "referral_test_" + uuid4().hex
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await conn.execute(
                text(
                    "CREATE TABLE users(id INTEGER PRIMARY KEY, telegram_id bigint, "
                    "username text,email text)"
                )
            )
            await conn.execute(text("INSERT INTO users(id) VALUES (1),(2),(3),(4)"))
            for model in (Referral, ReferralReward, BonusWithdrawal, Transaction):
                await conn.run_sync(model.__table__.create)
            await conn.execute(
                text("""
                INSERT INTO referrals(id,referrer_id,referred_id,level)
                VALUES (1,1,2,'FIRST'), (2,2,3,'FIRST'), (3,3,4,'FIRST')
            """)
            )
            async with AsyncSession(conn) as session:
                retort = RetortProvider().get_retort()
                conversion = RetortProvider().get_conversion_retort(retort, Mock())
                yield (
                    session,
                    ReferralDaoImpl(session, retort, conversion, Mock()),
                    PromocodeDaoImpl(session, conversion),
                )
    finally:
        await engine.dispose()


async def test_payment_audience_and_paying_invitees_in_postgres(referral_db):
    session, refs, promos = referral_db
    for status, test, total, issuer, expected in [
        ("PENDING", False, 100, None, 0),
        ("REFUNDED", False, 100, None, 0),
        ("COMPLETED", True, 100, None, 0),
        ("COMPLETED", False, 0, None, 0),
        ("COMPLETED", False, 100, 1, 0),
        ("COMPLETED", False, 100, None, 1),
        ("COMPLETED", False, 100, None, 2),
    ]:
        await session.execute(
            insert(Transaction).values(
                payment_id=uuid4(),
                user_id=2,
                status=status,
                is_test=test,
                issued_by=issuer,
                purchase_type="NEW",
                gateway_type="PLATEGA",
                currency="RUB",
                pricing={"final_amount": str(total)},
                plan_snapshot={},
            )
        )
        assert await promos.paid_purchases(2) == expected
        assert await refs.get_referrals_with_payment_count(1) == min(expected, 1)


async def test_legacy_depth_archive_and_replayed_bank_reward_in_postgres(referral_db):
    session, refs, _ = referral_db
    stats = await refs.get_user_referral_stats(1)
    assert (stats.referrals_level_1, stats.referrals_level_2, stats.referrals_level_3) == (1, 1, 1)
    assert not await refs.can_attach(1, 4)
    reward = ReferralRewardDto(
        user_id=1,
        payment_id=uuid4(),
        payment_level=3,
        banked=True,
        amount=7,
        is_issued=True,
        type=ReferralRewardType.EXTRA_DAYS,
    )
    assert await refs.create_reward(reward, 1)
    assert not await refs.create_reward(replace(reward, payment_level=2), 1)
    assert not await refs.create_reward(replace(reward, user_id=2), 1)
    await session.execute(text("UPDATE referrals SET detached_at=now() WHERE id=1"))
    assert await refs.previously_invited(2)
    assert await refs.balance(1) == 7
    assert (await refs.get_user_referral_stats(1)).referrals_level_3 == 0
    assert (await refs.get_stats()).total_referrals == 2


async def test_ad_after_rules_and_channel_resumes_once_for_the_same_shop_user():
    message = Message(
        message_id=1, date=datetime_now(), chat=Chat(id=11, type="private"), text="/start ad_abc"
    )
    redis = FakeRedis(decode_responses=True)
    links = AsyncMock()
    links.get_by_code.return_value = SimpleNamespace(is_active=True, allow_bot=True, promocode_id=5)
    container = AsyncMock()
    container.get.side_effect = [links, redis, redis, redis, redis]
    await remember_ad_offer(message, 11, container)
    assert not await pending_ad_offer(Mock(), UserDto(id=12, name="Other"), container)
    user = UserDto(id=11, name="Buyer")
    saved = await pending_ad_offer(Mock(), user, container)
    assert saved["expected_promo_id"] == 5
    assert saved["command"].args == "ad_abc"
    assert not await pending_ad_offer(Mock(), user, container)
    await redis.aclose()

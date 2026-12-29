import asyncio
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.db.models import Transaction
from app.core.enums import (
    Currency,
    PromocodeRewardType,
    PurchaseChannel,
    PurchaseType,
    SubscriptionStatus,
    TransactionStatus,
)
from app.modules.promocodes.dto import CreatePromocodeDto
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn import traffic_ranking as ranking_module
from app.modules.tobevpn.traffic_ranking import LifetimeTrafficRanking
from app.modules.tobevpn.usecases import get_device_yearly_stats as usecase_module
from app.modules.tobevpn.yearly_rewards import _description
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS
from tests.modules.tobevpn.test_panel import panel

__all__ = ["panel"]

URL = "/api/user/stats/yearly"
NOW = datetime(2027, 1, 5, 12, tzinfo=timezone.utc)
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2027, 1, 1, tzinfo=timezone.utc)
MID = datetime(2026, 6, 1, tzinfo=timezone.utc)
MOMENT = timedelta(microseconds=1)
PLAN_ID = 7
KEYS = ("BIG-THANKS", "THANKS", "FRIENDS", "RENEW", "LOYAL", "GIFT")


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    def set_now(now):
        monkeypatch.setattr(usecase_module, "datetime_now", lambda: now)

    set_now(NOW)
    return set_now


@pytest.fixture
async def customer(owner, session):
    # after the loyalty cutoff: the default tier is the plain gift
    await session.execute(
        text("UPDATE public.users SET created_at=:at"),
        {"at": datetime(2026, 10, 1, tzinfo=timezone.utc)},
    )
    session.expire_all()
    return owner.id


@pytest.fixture
def pay(session):
    count = 0

    async def add(user_id, price="100.00", at=MID, **fields):
        nonlocal count
        count += 1
        plan_id = fields.pop("plan_id", PLAN_ID)
        amount = Decimal(price)
        order = Transaction(
            **{
                "user_id": user_id,
                "plan_snapshot": make_plan_snapshot(plan_id=plan_id).to_json(),
                "duration_days": 30,
                "currency": Currency.RUB,
                "purchase_type": PurchaseType.NEW,
                "channel": PurchaseChannel.BOT,
                "status": TransactionStatus.PAID,
                "base_price": amount,
                "final_price": amount,
                "anchor_base_price": amount,
                "anchor_final_price": amount,
                "idempotency_key": f"order-{count}",
                "expires_at": at,
                "fulfilled_at": at,
                "paid_at": at,
                "created_at": at,
                **fields,
            }
        )
        session.add(order)
        await session.flush()
        return order.id

    return add


@pytest.fixture
def invite(session, add_user):
    count = 0

    async def add(referrer_id, at=MID):
        nonlocal count
        count += 1
        invitee = await add_user(1000 + count, f"invitee {count}")
        await session.execute(
            text("""
                INSERT INTO public.referrals (referrer_id,referred_id,level,created_at)
                VALUES (:referrer,:referred,1,:at)
            """),
            {"referrer": referrer_id, "referred": invitee.id, "at": at},
        )
        return invitee.id

    return add


@pytest.fixture
def subscribe(session, subscription_repository):
    async def add(user_id, *, expire_at=NOW + timedelta(days=10), created_at=MID, **fields):
        subscription = await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=user_id,
                remnawave_user_id=456,
                traffic_limit=100,
                device_limit=3,
                internal_squads=[],
                external_squad=None,
                expire_at=expire_at,
                url="https://panel.example/short",
                plan_snapshot=make_plan_snapshot(plan_id=PLAN_ID),
                **{"status": SubscriptionStatus.ACTIVE, **fields},
            )
        )
        await session.execute(
            text("UPDATE public.subscriptions SET created_at=:at WHERE id=:id"),
            {"at": created_at, "id": subscription.id},
        )
        session.expire_all()
        return subscription.id

    return add


@pytest.fixture
async def codes(session, promocode_repository):
    ids = {}
    for days, key in enumerate(KEYS, start=1):
        promocode = await promocode_repository.create(
            CreatePromocodeDto(
                code=f"CODE-{key}",
                reward_type=PromocodeRewardType.DURATION,
                reward=days,
                expires_at=datetime(2027, 3, 1, tzinfo=timezone.utc),
            )
        )
        ids[key] = promocode.id
        await session.execute(
            text("""
                INSERT INTO tobevpn.promo_flags (promocode_id,reset_traffic,yearly_reward_key)
                VALUES (:id,true,:key)
            """),
            {"id": promocode.id, "key": f"NY26-{key}"},
        )
    return ids


@pytest.fixture
async def eligible(customer, codes, subscribe, pay):
    """A running term paid for before the year, so the order itself moves no tier."""
    await subscribe(customer, created_at=START - timedelta(days=2))
    await pay(customer, at=START - timedelta(days=1))
    return customer


@pytest.fixture
def ask(client, device, panel):
    async def get(year=2026):
        params = {} if year is None else {"year": year}
        response = await client.get(URL, headers=HEADERS, params=params)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "private, no-store"
        return response.json()["data"]

    return get


@pytest.fixture
def grants(session):
    async def rows():
        result = await session.scalars(
            text("SELECT promocode_id FROM tobevpn.yearly_reward_grants")
        )
        return list(result)

    return rows


def traffic(total):
    return {
        "usedTrafficBytes": 1,
        "lifetimeUsedTrafficBytes": total,
        "onlineAt": None,
        "firstConnectedAt": None,
        "lastConnectedNodeUuid": None,
    }


async def test_empty_year_format(client, device, customer, panel):
    response = await client.get(URL, headers=HEADERS, params={"year": 2026})
    assert response.json() == {
        "success": True,
        "data": {
            "period_start": "2026-01-01T00:00:00Z",
            "period_end": "2027-01-01T00:00:00Z",
            "registered_at": "2026-10-01T00:00:00Z",
            "days_since_registration": 96,
            "invited_count": 0,
            "referral_rank": None,
            "invited_with_purchase_count": 0,
            "referral_bonus_days": 0,
            "referral_bonus_points": 0,
            "applied_promocode_count": 0,
            "completed_task_count": 0,
            "purchase_count": 0,
            "renewal_count": 0,
            "spent_by_currency": {},
            "traffic_lifetime_bytes": None,
            "traffic_percentile": None,
            "reward": None,
        },
    }


async def test_current_year_ends_now(ask, customer):
    data = await ask(None)
    assert (data["period_start"], data["period_end"]) == (
        "2027-01-01T00:00:00Z",
        "2027-01-05T12:00:00Z",
    )


async def test_refusals(client, device, session, panel, add_user):
    async def answer(**params):
        response = await client.get(URL, headers=HEADERS, params=params)
        assert "Cache-Control" not in response.headers
        return response.status_code, response.json()

    missing = (404, {"code": "NOT_FOUND", "detail": "Current Remnashop user not found"})
    # an unknown customer is named before a wrong year
    assert await answer(year=1999) == missing
    await add_user(123, "owner")
    for year in (2023, 2028, 99999):
        assert await answer(year=year) == (
            400,
            {"code": "REQUEST_INVALID", "detail": "year must be between 2024 and 2027"},
        )
    status_code, body = await answer(year="abc")
    assert (status_code, body["code"]) == (422, "REQUEST_INVALID")
    assert body["detail"][0]["loc"] == ["query", "year"]

    await session.execute(text("UPDATE public.users SET deleted_at=now()"))
    session.expire_all()
    assert await answer() == missing
    await session.execute(text("UPDATE tobevpn.linked_devices SET telegram_id=NULL"))
    assert await answer() == (
        403,
        {
            "code": "PERMISSION_DENIED",
            "detail": "Current device session is not linked to a Telegram user",
        },
    )
    assert (await client.get(URL)).status_code == 401


async def test_payments(ask, customer, pay, session, add_user):
    await pay(customer, "0.10", START)
    await pay(customer, "0.20", END - MOMENT, purchase_type=PurchaseType.RENEW)
    await pay(customer, "50.00", purchase_type=PurchaseType.CHANGE)
    await pay(customer, "3.00", currency=Currency.USD)
    await pay(customer, "200.00", currency=Currency.XTR, purchase_type=PurchaseType.RENEW)
    # none of these is money received in 2026
    await pay(customer, at=START - MOMENT)
    await pay(customer, at=END)
    await pay(customer, is_test=True)
    await pay(customer, "0.00")
    for status in set(TransactionStatus) - {TransactionStatus.PAID}:
        await pay(customer, status=status)
    await pay((await add_user(124, "other")).id)
    # issued by an admin: counts only once the customer has paid
    for paid_at in (None, MID):
        await session.execute(
            text("""
                INSERT INTO tobevpn.order_history
                (order_id,issued_by,paid_after_issue_at,import_status)
                VALUES (:id,1,:paid_at,'PAID')
            """),
            {"id": await pay(customer, "7.00"), "paid_at": paid_at},
        )

    data = await ask()
    assert list(data["spent_by_currency"].items()) == [
        ("USD", "3.00"),
        ("XTR", "200.00"),
        ("RUB", "57.30"),
    ]
    assert (data["purchase_count"], data["renewal_count"]) == (4, 2)


async def test_referrals(ask, customer, invite, pay, add_user):
    early = await invite(customer, START - MOMENT)
    first = await invite(customer, START)
    await invite(customer, END - MOMENT)
    late = await invite(customer, END)
    for invitee in (early, first, first, late):
        await pay(invitee)
    data = await ask()
    assert (data["invited_count"], data["referral_rank"]) == (2, 1)
    # invited earlier but paid this year still counts, invited after it doesn't
    assert data["invited_with_purchase_count"] == 2

    for telegram_id in (201, 202):
        rival = (await add_user(telegram_id, "rival")).id
        for _ in range(3):
            await invite(rival)
    assert (await ask())["referral_rank"] == 3


async def test_bonuses_and_activity(ask, customer, session, codes):
    async def bonus(kind, amount, at, reversed_at=None):
        await session.execute(
            text("""
                INSERT INTO public.referral_rewards
                (referrer_id,payment_key,type,amount,reversed_at,updated_at)
                VALUES (:user,gen_random_uuid()::text,:kind,
                        :amount,:reversed_at,:at)
            """),
            {
                "user": customer,
                "kind": kind,
                "amount": amount,
                "at": at,
                "reversed_at": reversed_at,
            },
        )

    await bonus("EXTRA_DAYS", 3, START)
    await bonus("EXTRA_DAYS", 4, MID)
    await bonus("POINTS", 50, END - MOMENT)
    await bonus("POINTS", 60, END)
    await bonus("POINTS", 70, MID, reversed_at=MID)

    for number, (state, at) in enumerate(
        [("completed", START), ("completed", END), ("pending", None)]
    ):
        task = await session.scalar(
            text("""
                INSERT INTO tobevpn.channel_tasks
                (title,channel_id,channel_url,days,reset_traffic,discount,active,deleted)
                VALUES ('task',:number,'url',1,false,0,true,false) RETURNING id
            """),
            {"number": number},
        )
        await session.execute(
            text("""
                INSERT INTO tobevpn.channel_claims
                (task_id,user_id,payload,status,subscription_applied,reset_started,
                 reset_applied,completed_at)
                VALUES (:task,:user,'{}',:state,true,true,true,:at)
            """),
            {"task": task, "user": customer, "state": state, "at": at},
        )
    await activate(session, customer, codes["GIFT"], at=MID)
    await activate(session, customer, codes["LOYAL"], at=END)

    data = await ask()
    assert (data["referral_bonus_days"], data["referral_bonus_points"]) == (7, 50)
    assert (data["applied_promocode_count"], data["completed_task_count"]) == (1, 1)


async def activate(session, user_id, promocode_id, at=NOW, status="APPLIED", reward="DURATION"):
    # a yearly code refuses anyone without its grant
    await session.execute(
        text("""
            INSERT INTO tobevpn.yearly_reward_grants (user_id,campaign_year,promocode_id)
            SELECT :user,2000+:code,:code WHERE NOT EXISTS (
                SELECT FROM tobevpn.yearly_reward_grants WHERE user_id=:user AND promocode_id=:code)
        """).bindparams(user=user_id, code=promocode_id)
    )
    await session.execute(
        text("""
            INSERT INTO tobevpn.promocode_activations
            (promocode_id,user_id,activated_at,code_snapshot,reward_type_snapshot,status)
            VALUES (:code,:user,:at,'CODE',CAST(:reward AS tobevpn.promocode_reward_type),:status)
        """),
        {"code": promocode_id, "user": user_id, "at": at, "status": status, "reward": reward},
    )


async def test_reward_format(ask, eligible, grants, codes):
    assert (await ask())["reward"] == {
        "type": "promocode",
        "code": "CODE-GIFT",
        "title": "🎁 Новогодний подарок",
        "description": "+6 дней к подписке и сброс использованного трафика",
        # the campaign ends before the code does
        "expires_at": "2027-01-31T17:00:00Z",
        "claimed": False,
    }
    assert await grants() == [codes["GIFT"]]


async def test_deleting_a_granted_code_does_not_issue_a_second_gift(
    ask, eligible, codes, promocode_repository, pay, grants
):
    assert (await ask())["reward"]["code"] == "CODE-GIFT"
    await promocode_repository.delete(codes["GIFT"])
    await pay(eligible, "950")
    assert (await ask())["reward"] is None
    assert await grants() == [None]


async def test_reward_ends_with_its_code(ask, eligible, session):
    await session.execute(text("UPDATE public.promocodes SET expires_at='2027-01-20T00:00Z'"))
    assert (await ask())["reward"]["expires_at"] == "2027-01-20T00:00:00Z"


@pytest.mark.parametrize(
    ("spent", "code"),
    [
        ("899.99", "CODE-GIFT"),
        ("900.00", "CODE-THANKS"),
        ("1499.99", "CODE-THANKS"),
        ("1500.00", "CODE-BIG-THANKS"),
    ],
)
async def test_spending_tiers(ask, eligible, pay, spent, code):
    await pay(eligible, spent)
    await pay(eligible, "5000.00", currency=Currency.XTR)
    assert (await ask())["reward"]["code"] == code


async def test_tier_priority(ask, eligible, pay, invite, session):
    async def tier():
        await session.execute(text("DELETE FROM tobevpn.yearly_reward_grants"))
        return (await ask())["reward"]["code"].removeprefix("CODE-")

    cutoff = datetime(2026, 9, 1, tzinfo=timezone.utc)
    for registered_at, expected in ((cutoff + MOMENT, "GIFT"), (cutoff, "LOYAL")):
        await session.execute(text("UPDATE public.users SET created_at=:at"), {"at": registered_at})
        session.expire_all()
        assert await tier() == expected
    await pay(eligible, "1.00", purchase_type=PurchaseType.RENEW)
    assert await tier() == "LOYAL"
    await pay(eligible, "1.00", purchase_type=PurchaseType.RENEW)
    assert await tier() == "RENEW"
    await pay(await invite(eligible))
    assert await tier() == "RENEW"
    await pay(await invite(eligible))
    assert await tier() == "FRIENDS"
    await pay(eligible, "898.00")
    assert await tier() == "THANKS"
    await pay(eligible, "600.00")
    assert await tier() == "BIG-THANKS"


async def test_grant_window(ask, eligible, clock, grants):
    issue_start = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    issue_end = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    for now in (issue_start - MOMENT, issue_end):
        clock(now)
        assert (await ask())["reward"] is None
    assert await grants() == []
    clock(issue_start)
    assert (await ask())["reward"] is not None
    assert len(await grants()) == 1


async def test_last_moment_of_issue(ask, eligible, clock):
    clock(datetime(2027, 1, 15, 12, tzinfo=timezone.utc) - MOMENT)
    assert (await ask())["reward"] is not None


async def test_redeem_window(ask, eligible, clock, subscribe):
    assert (await ask())["reward"] is not None
    redeem_end = datetime(2027, 1, 31, 17, tzinfo=timezone.utc)
    # by now the subscription has run out, which no longer matters
    clock(redeem_end - MOMENT)
    assert (await ask())["reward"] is not None
    clock(redeem_end)
    assert (await ask())["reward"] is None


async def test_only_the_campaign_year_brings_it(ask, eligible, grants, clock):
    for year in (None, 2025, 2027):
        assert (await ask(year))["reward"] is None
    # the current year being 2026 isn't asking for it
    clock(datetime(2026, 12, 31, 12, tzinfo=timezone.utc))
    assert (await ask(None))["reward"] is None
    assert await grants() == []


async def test_first_grant_stays(ask, eligible, pay, grants, codes):
    first = (await ask())["reward"]
    await pay(eligible, "2000.00")
    assert (await ask())["reward"] == first
    assert await grants() == [codes["GIFT"]]


@pytest.mark.parametrize(
    "problem",
    ["none", "trial", "unlimited", "expired", "disabled", "unpaid", "refunded", "other plan"],
)
async def test_no_paid_term(ask, customer, codes, subscribe, pay, grants, problem):
    fields = {
        "trial": {"is_trial": True},
        "unlimited": {"expire_at": datetime(2099, 1, 1, tzinfo=timezone.utc)},
        "expired": {"expire_at": NOW},
        "disabled": {"status": SubscriptionStatus.DISABLED},
    }.get(problem, {})
    if problem != "none":
        await subscribe(customer, created_at=MID - MOMENT, **fields)
    if problem == "refunded":
        await pay(customer, status=TransactionStatus.REFUNDED, at=MID + MOMENT)
    if problem != "unpaid":
        await pay(customer, plan_id=8 if problem == "other plan" else PLAN_ID)
    assert (await ask())["reward"] is None
    assert await grants() == []


async def test_limited_term_counts(ask, customer, codes, subscribe, pay):
    await subscribe(customer, status=SubscriptionStatus.LIMITED)
    await pay(customer)
    assert (await ask())["reward"] is not None


async def test_order_of_an_earlier_subscription(ask, customer, codes, subscribe, pay, session):
    await subscribe(customer, created_at=MID)
    order = await pay(customer, at=MID - MOMENT)
    assert (await ask())["reward"] is None
    # an old order without the date can't be told apart, so it counts
    await session.execute(
        text("UPDATE public.transactions SET fulfilled_at=NULL WHERE id=:id"), {"id": order}
    )
    assert (await ask())["reward"] is not None


async def test_free_replacement(ask, customer, codes, subscribe, pay, session):
    await subscribe(customer, created_at=MID)
    await pay(customer)
    await activate(session, customer, codes["LOYAL"], at=MID, reward="SUBSCRIPTION")
    assert (await ask())["reward"] is None
    await pay(customer, "1.00", at=MID + MOMENT)
    assert (await ask())["reward"] is not None


async def test_claimed(ask, eligible, session, codes, add_user):
    assert (await ask())["reward"]["claimed"] is False
    await activate(session, (await add_user(124, "other")).id, codes["GIFT"])
    await activate(session, eligible, codes["GIFT"], status="PENDING")
    assert (await ask())["reward"]["claimed"] is False
    await session.execute(text("UPDATE tobevpn.promocode_activations SET status='APPLIED'"))
    assert (await ask())["reward"]["claimed"] is True


async def test_blocked(ask, eligible, session, grants):
    await session.execute(text("UPDATE public.users SET is_blocked=true"))
    session.expire_all()
    assert (await ask())["reward"] is None
    assert await grants() == []


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE public.promocodes SET is_active=false",
        "UPDATE public.promocodes SET reward=0",
        "UPDATE public.promocodes SET reward_type='TRAFFIC'",
        "UPDATE public.promocodes SET expires_at=NULL",
        "UPDATE public.promocodes SET expires_at='2027-01-05T12:00Z'",
        "UPDATE tobevpn.promo_flags SET deleted_at=now()",
        "UPDATE tobevpn.promo_flags SET reset_traffic=false",
        "DELETE FROM tobevpn.promo_flags",
    ],
)
@pytest.mark.parametrize("is_granted", [False, True])
async def test_unusable_code(ask, eligible, session, grants, change, is_granted):
    if is_granted:
        assert (await ask())["reward"] is not None
    await session.execute(text(change))
    assert (await ask())["reward"] is None
    assert len(await grants()) == is_granted


@pytest.mark.parametrize(
    ("days", "words"),
    [
        (1, "1 день"),
        (3, "3 дня"),
        (5, "5 дней"),
        (11, "11 дней"),
        (21, "21 день"),
        (112, "112 дней"),
    ],
)
def test_day_forms(days, words):
    assert _description(days) == f"+{words} к подписке и сброс использованного трафика"


async def test_traffic(ask, customer, panel):
    panel.add(1, userTraffic=traffic(300))
    panel.add(2, userTraffic=traffic(200))
    panel.add(3, telegramId=124, userTraffic=traffic(501))
    panel.add(4, telegramId=125, userTraffic=traffic(10))
    # no Telegram, no part in the ranking
    panel.add(5, telegramId=None, userTraffic=traffic(9000))
    data = await ask()
    assert (data["traffic_lifetime_bytes"], data["traffic_percentile"]) == (500, 34)


@pytest.mark.parametrize("problem", ["refused", "silent"])
async def test_panel_down(ask, eligible, panel, problem):
    panel.broken["/api/users"] = problem
    data = await ask()
    assert (data["traffic_lifetime_bytes"], data["traffic_percentile"]) == (None, None)
    assert data["reward"] is not None


async def test_slow_ranking_keeps_the_total(ask, customer, panel, test_container, monkeypatch):
    async def never():
        await asyncio.sleep(60)

    ranking = await test_container.get(LifetimeTrafficRanking)
    monkeypatch.setattr(ranking, "_load", never)
    panel.add(1, userTraffic=traffic(300))
    started = time.monotonic()
    data = await ask()
    # the panel fixture cuts the shared time limit to 0.3 s
    assert time.monotonic() - started < 2
    assert (data["traffic_lifetime_bytes"], data["traffic_percentile"]) == (300, None)
    assert ranking._refresh is not None
    await ranking.aclose()


class Stream:
    """Panel users by telegram id, two a page. A cleared `gate` holds the load."""

    def __init__(self, users):
        self.users, self.calls, self.error = users, 0, None
        self.gate = asyncio.Event()
        self.gate.set()

    async def get_users_stream(self, *, size, cursor):
        self.calls += 1
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        start = cursor or 0
        page = self.users[start : start + 2]
        has_more = start + 2 < len(self.users)
        return SimpleNamespace(
            users=[
                SimpleNamespace(telegram_id=telegram_id, lifetime_used_traffic_bytes=float(total))
                for telegram_id, total in page
            ],
            has_more=has_more,
            next_cursor=str(start + 2) if has_more else None,
        )


@pytest.fixture
async def ranking_of(monkeypatch):
    rankings = []

    def make(users):
        stream = Stream(users)
        ranking = LifetimeTrafficRanking(SimpleNamespace(users=stream))
        rankings.append(ranking)
        return ranking, stream

    monkeypatch.setattr(ranking_module, "_FIRST_LOAD_WAIT_S", 0.05)
    yield make
    for ranking in rankings:
        await ranking.aclose()


async def test_percentile(ranking_of):
    # two profiles of one customer add up; no Telegram id, no place
    ranking, stream = ranking_of([(1, 100), (2, 200), (3, 150), (3, 150), (None, 999), (0, 999)])
    assert [await ranking.percentile(1, 100), await ranking.percentile(2, 200)] == [67, 34]
    assert await ranking.percentile(3, 300) == 1
    # the live total replaces the older own one
    assert await ranking.percentile(3, 250) == 1
    assert await ranking.percentile(1, 1000) == 1
    # not in the snapshot yet: one more in the population
    assert [await ranking.percentile(9, 0), await ranking.percentile(9, 200)] == [75, 25]
    assert stream.calls == 3


async def test_empty_ranking(ranking_of):
    ranking, _ = ranking_of([(None, 5)])
    assert await ranking.percentile(1, 5) is None


async def test_first_load_is_shared_and_never_holds(ranking_of):
    ranking, stream = ranking_of([(1, 100)])
    stream.gate.clear()
    answers = await asyncio.gather(*(ranking.percentile(1, 100) for _ in range(5)))
    assert (answers, stream.calls) == ([None] * 5, 1)
    # a request that went away doesn't take the load with it
    waiting = asyncio.create_task(ranking.percentile(1, 100))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting})
    stream.gate.set()
    assert await ranking.percentile(1, 100) == 1
    assert stream.calls == 1


async def test_stale_ranking_serves_while_it_refreshes(ranking_of, monkeypatch):
    clock = 1000.0
    monkeypatch.setattr(ranking_module, "monotonic", lambda: clock)
    monkeypatch.setattr(ranking_module, "_FIRST_LOAD_WAIT_S", 30)
    ranking, stream = ranking_of([(1, 100), (2, 200)])
    assert await ranking.percentile(1, 100) == 50
    clock += 3 * 3600 - 1
    assert await ranking.percentile(1, 100) == 50
    assert stream.calls == 1

    clock += 1
    stream.users = [(1, 100)]
    stream.gate.clear()
    assert await asyncio.wait_for(ranking.percentile(1, 100), 1) == 50
    refresh = ranking._refresh
    assert refresh is not None
    stream.gate.set()
    await refresh
    assert await ranking.percentile(1, 100) == 1


async def test_failed_refresh_waits_a_minute(ranking_of, monkeypatch):
    clock = 1000.0
    monkeypatch.setattr(ranking_module, "monotonic", lambda: clock)
    ranking, stream = ranking_of([(1, 100)])
    stream.error = RuntimeError("secret answer")
    assert await ranking.percentile(1, 100) is None
    clock += 59
    assert await ranking.percentile(1, 100) is None
    assert stream.calls == 1
    clock += 1
    stream.error = None
    assert await ranking.percentile(1, 100) == 1
    assert stream.calls == 2


async def test_container_close_stops_the_load(test_container, monkeypatch):
    ranking = await test_container.get(LifetimeTrafficRanking)
    stream = Stream([])
    stream.gate.clear()
    monkeypatch.setattr(ranking_module, "_FIRST_LOAD_WAIT_S", 0.01)
    monkeypatch.setattr(ranking, "_remnawave_sdk", SimpleNamespace(users=stream))
    await ranking.percentile(1, 1)
    refresh = ranking._refresh
    await test_container.close()
    assert refresh.cancelled()

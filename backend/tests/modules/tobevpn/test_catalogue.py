import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from remnapy.exceptions import ApiError, ApiErrorResponse
from sqlalchemy import text

from app.core.db.models.bot_settings import BotSettings
from app.core.enums import PaymentGatewayType, PlanAvailability, SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.settings.dto import UpdateShopSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn.usecases import get_device_catalogue
from app.modules.transactions.checkout_pricing import CheckoutPricer
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS, add_session

CATALOGUE = "/api/purchase/plans"
KIND = PaymentGatewayType.YOOKASSA


@pytest.fixture
async def shop(session, gateway_repository):
    await session.merge(BotSettings(id=1, username="shop_bot"))
    await gateway_repository.update_settings(KIND, {"shop_id": "123", "api_key": "test"})
    await gateway_repository.set_active(KIND, True)
    await gateway_repository.set_channels(KIND, telegram_enabled=True, cabinet_enabled=False)
    await gateway_repository.set_markup(KIND, None, Decimal("10"))


@pytest.fixture
def catalogue(client, device):
    async def get(headers=HEADERS, **params):
        response = await client.get(CATALOGUE, headers=headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    return get


@pytest.fixture
def subscribe(subscription_repository, owner):
    async def add(plan_id, *, expire_at=None, is_trial=False, **snapshot):
        created = await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=owner.id,
                remnawave_user_id=501,
                status=SubscriptionStatus.ACTIVE,
                traffic_limit=100,
                device_limit=3,
                expire_at=expire_at or datetime_now() + timedelta(days=30),
                url="https://panel.example/501",
                is_trial=is_trial,
                plan_snapshot=make_plan_snapshot(plan_id=plan_id, **snapshot),
            )
        )
        return created.id

    return add


async def test_answer(catalogue, shop, add_plan, owner):
    plan = await add_plan("pro_1", durations=((30, 500), (90, 1200)))
    data = await catalogue(telegram_id=123)
    assert (data["telegram_id"], data["effective_discount_percent"]) == (123, 0)
    (found,) = data["plans"]
    first, second = found.pop("durations")
    assert found == {
        "id": plan,
        "public_code": "pro_1",
        "name": "pro_1",
        "description": None,
        "type": "BOTH",
        "availability": "ALL",
        "purchase_type": "NEW",
        "traffic_limit": 100,
        "traffic_limit_strategy": "NO_RESET",
        "device_limit": 3,
        "tag": None,
        "order_index": found["order_index"],
        "internal_squad_uuids": [],
        "external_squad_uuid": None,
    }
    assert first["days"] == 30 and second["days"] == 90
    assert first["bot_start_param"] == "plan_pro_1"
    assert first["bot_payment_url"] == "https://t.me/shop_bot?start=plan_pro_1"
    assert [(p["currency"], p["discount_percent"]) for p in first["prices"]] == [
        # the anchor currency of a fresh shop
        ("USD", 0)
    ]
    assert Decimal(first["prices"][0]["amount"]) == 500
    (method,) = first["payment_methods"]
    assert isinstance(method["final_amount"], str)
    assert (method["gateway_type"], method["currency"]) == ("YOOKASSA", "RUB")
    assert Decimal(method["final_amount"]) == 550
    assert Decimal(second["payment_methods"][0]["final_amount"]) == 1320
    (option,) = method["options"]
    assert Decimal(option["plan_amount"]) == 500 and Decimal(option["markup_amount"]) == 50


async def test_which_plans_are_listed(catalogue, shop, add_plan, owner, subscribe, session):
    for availability in PlanAvailability:
        await add_plan(availability.value, availability)
    await add_plan("trial", trial=True)
    await add_plan("hidden", active=False)

    async def names():
        return {plan["name"] for plan in (await catalogue())["plans"]}

    assert await names() == {"ALL", "NEW"}
    await session.execute(
        text("UPDATE public.plans SET allowed_telegram_ids='{123}' WHERE name='ALLOWED'")
    )
    session.expire_all()
    # a trial isn't a purchase
    await subscribe(990_000, is_trial=True)
    assert await names() == {"ALL", "NEW", "ALLOWED"}
    await session.execute(text("UPDATE public.subscriptions SET is_trial=false"))
    assert await names() == {"ALL", "EXISTING", "ALLOWED"}


async def test_purchase_types(catalogue, shop, add_plan, subscribe, session):
    own, other = await add_plan("own"), await add_plan("other")
    subscription = await subscribe(own)

    async def types():
        plans = (await catalogue())["plans"]
        for plan in plans:
            for duration in plan["durations"]:
                assert duration["bot_start_param"] == "buy"
        return {
            plan["id"]: (
                plan["purchase_type"],
                bool(plan["durations"][0]["bot_payment_url"]),
                len(plan["durations"][0]["payment_methods"]),
            )
            for plan in plans
        }

    assert await types() == {own: ("RENEW", True, 1), other: ("CHANGE", True, 1)}
    # an unlimited one can't be renewed or changed to itself, yet the plan stays listed
    await session.execute(
        text("UPDATE public.subscriptions SET expire_at=:at WHERE id=:id"),
        {"at": datetime(2099, 1, 1, tzinfo=timezone.utc), "id": subscription},
    )
    session.expire_all()
    assert await types() == {own: ("CHANGE", False, 0), other: ("CHANGE", True, 1)}


async def test_change_credit(catalogue, shop, add_plan, subscribe, session):
    await add_plan("other")
    await subscribe(990_000)
    await SettingsRepository(session).update_shop_settings(
        UpdateShopSettingsDto(
            plan_change_credit_enabled=True,
            fields_set=frozenset({"plan_change_credit_enabled"}),
        )
    )
    (plan,) = (await catalogue())["plans"]
    assert Decimal(plan["durations"][0]["payment_methods"][0]["final_amount"]) == 550


@pytest.mark.parametrize("panel", ["refuses", "unreachable", "silent"])
async def test_a_failing_panel_leaves_the_plans(
    catalogue, shop, add_plan, owner, monkeypatch, panel
):
    await add_plan("pro")

    async def fail(*args, **kwargs):
        if panel == "refuses":
            raise ApiError(500, ApiErrorResponse(message="offline", code="A000"))
        if panel == "unreachable":
            raise httpx.ConnectError("offline")
        await asyncio.sleep(30)

    monkeypatch.setattr(get_device_catalogue, "_PRICING_TIMEOUT_S", 0.2)
    monkeypatch.setattr(CheckoutPricer, "load_purchasable_plans", fail)
    (plan,) = (await catalogue())["plans"]
    (duration,) = plan["durations"]
    assert duration["prices"] and duration["payment_methods"] == []
    assert duration["bot_payment_url"] == ""


async def test_a_code_telegram_cannot_carry(catalogue, shop, add_plan, owner):
    await add_plan("про 1")
    (plan,) = (await catalogue())["plans"]
    assert plan["durations"][0]["bot_payment_url"] == "https://t.me/shop_bot?start=buy"


async def test_a_longer_period_shows_what_it_saves(catalogue, shop, add_plan, owner, session):
    plan = await add_plan("pro", durations=((30, 100), (90, 210), (0, 5000)))
    await session.execute(
        text(
            "INSERT INTO public.plan_price_overrides(plan_duration_id,currency,price)"
            " SELECT id,'XTR',days+1 FROM public.plan_durations WHERE plan_id=:plan"
        ),
        {"plan": plan},
    )

    async def discounts():
        (found,) = (await catalogue())["plans"]
        return [[p["discount_percent"] for p in d["prices"]] for d in found["durations"]]

    assert await discounts() == [[0, 0], [0, 0], [0, 0]]
    await session.execute(
        text("INSERT INTO tobevpn.plan_flags(plan_id,show_duration_discount) VALUES(:plan,true)"),
        {"plan": plan},
    )
    # 210 instead of 300, and 91 stars instead of 93
    assert await discounts() == [[0, 0], [30, 2], [0, 0]]


@pytest.mark.parametrize("broken", ["payments", "username", "blocked"])
async def test_nothing_to_pay_with(catalogue, shop, add_plan, owner, session, broken):
    await add_plan("pro")
    query = {
        "payments": "INSERT INTO public.access_settings(id,payments_enabled) VALUES(1,false)"
        " ON CONFLICT(id) DO UPDATE SET payments_enabled=false",
        "username": "UPDATE public.bot_settings SET username=NULL",
        "blocked": "UPDATE public.users SET is_blocked=true",
    }[broken]
    await session.flush()
    await session.execute(text(query))
    session.expire_all()
    (plan,) = (await catalogue())["plans"]
    (duration,) = plan["durations"]
    assert duration["payment_methods"] == [] and len(duration["prices"]) == 1
    assert bool(duration["bot_payment_url"]) == (broken == "payments")


async def test_an_unsellable_plan_hides_no_other(catalogue, shop, add_plan, owner, session):
    await add_plan("good")
    bad = await add_plan("bad", durations=((30, 0),))
    # free in the anchor by mistake, priced elsewhere: checkout refuses it
    await session.execute(
        text(
            "INSERT INTO public.plan_price_overrides(plan_duration_id,currency,price)"
            " SELECT id,'XTR',5 FROM public.plan_durations WHERE plan_id=:plan"
        ),
        {"plan": bad},
    )
    empty = await add_plan("empty", durations=())
    plans = {plan["name"]: plan for plan in (await catalogue())["plans"]}
    assert plans["good"]["durations"][0]["payment_methods"]
    assert plans["bad"]["durations"][0]["payment_methods"] == []
    assert plans["bad"]["durations"][0]["bot_payment_url"] == ""
    assert (plans["empty"]["id"], plans["empty"]["durations"]) == (empty, [])


async def test_prices_are_personal(catalogue, shop, add_plan, owner, add_user, session):
    await add_plan("pro")
    other = await add_user(777, "other")
    await add_session(session, "other-device", "other-token")
    await session.execute(
        text(
            "INSERT INTO tobevpn.linked_devices(device_id,telegram_id,anon_traffic_bytes)"
            " VALUES('other-device',777,0)"
        )
    )
    for user, discount in ((owner, 20), (other, 50)):
        await session.execute(
            text("UPDATE public.users SET personal_discount=:discount WHERE id=:id"),
            {"discount": discount, "id": user.id},
        )
    session.expire_all()

    async def price(headers):
        data = await catalogue(headers)
        method = data["plans"][0]["durations"][0]["payment_methods"][0]
        return data["effective_discount_percent"], Decimal(method["final_amount"])

    others = {"Authorization": "Bearer other-token"}
    for _ in range(2):
        assert await price(HEADERS) == (20, 440)
        assert await price(others) == (50, 275)


async def test_refusals(client, device, add_user):
    assert (await client.get(CATALOGUE)).status_code == 401
    missing = await client.get(CATALOGUE, headers=HEADERS)
    assert (missing.status_code, missing.json()["detail"]) == (404, "User not found")
    await add_user(123, "owner")
    foreign = await client.get(CATALOGUE, headers=HEADERS, params={"telegram_id": 124})
    assert foreign.status_code == 403
    assert foreign.json()["detail"] == "telegram_id does not match current device session"

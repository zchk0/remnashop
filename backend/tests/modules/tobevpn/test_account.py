from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest
from dishka import Scope
from remnapy import RemnawaveSDK
from remnapy.enums import TrafficLimitStrategy
from sqlalchemy import text

from app.core.db.models.addon_entitlement import AddOnEntitlement
from app.core.enums import AddOnType, SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn import GetCurrentSubscriptionUseCase
from app.modules.tobevpn.traffic_reset import next_device_reset
from tests.fakes.remnawave import _user_payload
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS

ACCOUNT = "/api/subscription/current-plan"
FOREVER = datetime(2099, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def add_subscription(session, subscription_repository, owner):
    async def add(panel_id, plan_id=1, *, snapshot=None, columns=None, **values):
        data = {
            "user_id": owner.id,
            "remnawave_user_id": panel_id,
            "status": SubscriptionStatus.ACTIVE,
            "traffic_limit": 100,
            "device_limit": 3,
            "expire_at": datetime_now() + timedelta(days=30),
            "url": f"https://panel.example/{panel_id}",
            "plan_snapshot": make_plan_snapshot(plan_id=plan_id, **(snapshot or {})),
        }
        created = await subscription_repository.create(CreateSubscriptionDto(**data | values))
        for name, value in (columns or {}).items():
            await session.execute(
                text(f"UPDATE public.subscriptions SET {name}=:value WHERE id=:id"),
                {"value": value, "id": created.id},
            )
        return created.id

    return add


@pytest.fixture
def account(client, device):
    async def get():
        response = await client.get(ACCOUNT, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["success"] is True
        return response.json()["data"]

    return get


async def test_without_a_subscription(account, owner):
    assert await account() == {
        "telegram_id": 123,
        "name": "owner",
        "username": None,
        "is_admin": False,
        "renewal_url": None,
        "current_plan": None,
        "subscription": None,
    }


async def test_answer(account, bot, add_plan, add_subscription, session):
    squad = UUID(int=7)
    plan = await add_plan("Pro", squads=(squad,))
    subscription = await add_subscription(
        77,
        plan,
        snapshot={"name": "Old name", "tag": "PRO", "internal_squads": [squad]},
        expire_at=datetime(2098, 5, 1, 10, 30, 15, 120000, tzinfo=timezone.utc),
        columns={
            "created_at": datetime(2026, 1, 2, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 1, 3, 4, 5, 6, 700000, tzinfo=timezone.utc),
        },
    )
    await session.execute(
        text(
            "INSERT INTO tobevpn.subscription_extra(subscription_id,panel_user_id,user_remna_id)"
            " VALUES(:id,77,:remna)"
        ),
        {"id": subscription, "remna": UUID(int=5)},
    )
    data = await account()
    assert data["renewal_url"] == f"https://t.me/shop_bot?start=buy_{plan}_30"
    assert data["current_plan"] == {
        "id": plan,
        # as it was sold, not as the plan is named now
        "name": "Old name",
        "type": "BOTH",
        "tag": "PRO",
        "is_trial": False,
        "duration_days": 30,
        "traffic_limit": 100,
        "traffic_limit_bytes": 100 * 1024**3,
        "traffic_limit_strategy": "NO_RESET",
        "device_limit": 3,
        "internal_squad_uuids": [str(squad)],
        "external_squad_uuid": None,
    }
    assert data["subscription"] == {
        "id": subscription,
        "user_remna_id": str(UUID(int=5)),
        "panel_user_id": 77,
        "status": "ACTIVE",
        "stored_status": "ACTIVE",
        "is_active": True,
        "is_expired": False,
        "is_unlimited": False,
        "is_trial": False,
        "traffic_limit": 100,
        "traffic_limit_bytes": 100 * 1024**3,
        "traffic_limit_strategy": "NO_RESET",
        "next_traffic_reset_at": None,
        "next_traffic_reset_at_ts": None,
        "device_limit": 3,
        "expire_at": "2098-05-01T10:30:15.120000+00:00",
        "expire_at_ts": 4049778615,
        "created_at": "2026-01-02T00:00:00+00:00",
        "created_at_ts": 1767312000,
        "updated_at": "2026-01-03T04:05:06.700000+00:00",
        "updated_at_ts": 1767413106,
        "url": "https://panel.example/77",
    }


async def test_which_subscription_is_current(
    account, add_subscription, owner, session, test_container
):
    # links to the bot act on the subscription the app shows
    async def linked():
        async with test_container(scope=Scope.REQUEST) as request:
            return await (await request.get(GetCurrentSubscriptionUseCase))(owner)

    assert await linked() is None
    old = {"created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    active = await add_subscription(1, columns=old)
    newer = await add_subscription(2, status=SubscriptionStatus.EXPIRED)
    await add_subscription(3, status=SubscriptionStatus.DELETED)
    assert (await account())["subscription"]["id"] == await linked() == active

    await session.execute(
        text("INSERT INTO tobevpn.profile(user_id,current_subscription_id) VALUES(:u,:s)"),
        {"u": owner.id, "s": newer},
    )
    assert (await account())["subscription"]["id"] == await linked() == newer

    # the chosen one is gone: back to the rule
    await session.execute(
        text("UPDATE public.subscriptions SET status='DELETED' WHERE id=:id"), {"id": newer}
    )
    assert (await account())["subscription"]["id"] == active


async def test_someone_elses_choice_is_ignored(account, add_subscription, owner, session, add_user):
    mine = await add_subscription(1)
    foreign = await add_subscription(2, user_id=(await add_user(50, "other")).id)
    await session.execute(
        text("INSERT INTO tobevpn.profile(user_id,current_subscription_id) VALUES(:u,:s)"),
        {"u": owner.id, "s": foreign},
    )
    assert (await account())["subscription"]["id"] == mine


@pytest.mark.parametrize(
    ("stored", "expires_in", "grace_in", "shown"),
    [
        ("ACTIVE", 5, None, "ACTIVE"),
        ("LIMITED", 5, None, "LIMITED"),
        ("ACTIVE", -1, None, "EXPIRED"),
        ("LIMITED", -1, None, "EXPIRED"),
        ("ACTIVE", -1, 2, "ACTIVE"),
        ("ACTIVE", -3, -1, "EXPIRED"),
        ("EXPIRED", -1, 2, "EXPIRED"),
        ("DISABLED", -1, None, "DISABLED"),
    ],
)
async def test_status(account, add_subscription, stored, expires_in, grace_in, shown):
    now = datetime_now()
    grace = now + timedelta(days=grace_in) if grace_in is not None else None
    await add_subscription(
        1,
        status=SubscriptionStatus(stored),
        expire_at=now + timedelta(days=expires_in),
        columns={"grace_until": grace},
    )
    found = (await account())["subscription"]
    assert (found["status"], found["stored_status"]) == (shown, stored)
    assert found["is_active"] == (shown == "ACTIVE")
    assert found["is_expired"] == (shown == "EXPIRED")


async def test_trial_and_unlimited(account, bot, add_plan, add_subscription):
    plan = await add_plan("Pro")
    await add_subscription(1, plan, is_trial=True, expire_at=FOREVER)
    data = await account()
    assert data["subscription"]["is_unlimited"] and data["subscription"]["is_trial"]
    # nothing to renew
    assert data["renewal_url"] is None


async def test_add_ons_stay_out_of_the_limits(
    account, add_subscription, session, subscription_repository
):
    subscription = await add_subscription(1)
    for kind, amount in ((AddOnType.TRAFFIC, 50), (AddOnType.DEVICES, 2)):
        session.add(
            AddOnEntitlement(
                subscription_id=subscription, type=kind, amount=amount, granted_at=datetime_now()
            )
        )
    await session.flush()
    assert (await subscription_repository.get_by_id(subscription)).effective_device_limit == 5
    found = (await account())["subscription"]
    assert (found["traffic_limit"], found["device_limit"]) == (100, 3)


async def test_no_renewal_link(account, bot, add_plan, add_subscription, session):
    """The link leads to the same plan and period, so either changed means no link."""
    plan = await add_plan("Pro")
    await add_subscription(1, plan)
    assert (await account())["renewal_url"]

    changes = (
        ("plans", "device_limit", "9", "3"),
        ("plans", "is_active", "false", "true"),
        ("plans", "availability", "'LINK'", "'ALL'"),
        ("plan_durations", "days", "31", "30"),
    )
    for table, column, changed, restored in changes:
        for value in (changed, restored):
            await session.execute(text(f"UPDATE public.{table} SET {column}={value}"))
            session.expire_all()
            assert bool((await account())["renewal_url"]) == (value == restored), column
    await session.execute(text("UPDATE public.bot_settings SET token=NULL"))
    session.expire_all()
    assert (await account())["renewal_url"] is None


async def test_plan_deleted_since(account, bot, add_subscription):
    await add_subscription(1, 990_000)
    data = await account()
    assert (data["current_plan"]["id"], data["current_plan"]["type"]) == (990_000, "BOTH")
    assert data["renewal_url"] is None


class TestTrafficReset:
    CREATED = datetime(2026, 1, 31, 12, tzinfo=timezone.utc)

    @pytest.fixture
    async def panel(self, test_container, remnawave_sdk, remnawave_store, monkeypatch):
        sdk = await test_container.get(RemnawaveSDK)
        monkeypatch.setattr(sdk, "users", remnawave_sdk.users)

        def put(strategy, limit=1, last_reset_at=None):
            payload = _user_payload(
                user_id=1,
                username="u",
                expire_at=FOREVER,
                traffic_limit_bytes=limit,
                traffic_limit_strategy=strategy,
            )
            payload["createdAt"] = self.CREATED.isoformat()
            payload["lastTrafficResetAt"] = last_reset_at and last_reset_at.isoformat()
            remnawave_store[1] = payload

        return put

    async def test_the_panel_decides(self, account, add_subscription, panel):
        await add_subscription(1, traffic_limit_strategy=TrafficLimitStrategy.MONTH)
        panel("MONTH_ROLLING")
        expected = next_device_reset(
            TrafficLimitStrategy.MONTH_ROLLING, self.CREATED, datetime_now()
        )
        found = (await account())["subscription"]
        assert found["next_traffic_reset_at"] == expected.isoformat()
        assert found["next_traffic_reset_at_ts"] == int(expected.timestamp())
        # the panel no longer limits the traffic
        panel("MONTH", limit=0)
        assert (await account())["subscription"]["next_traffic_reset_at"] is None

    async def test_silent_panel(self, account, add_subscription, session):
        subscription = await add_subscription(
            1, traffic_limit_strategy=TrafficLimitStrategy.MONTH_ROLLING
        )
        assert (await account())["subscription"]["next_traffic_reset_at"] is None
        await session.execute(
            text("UPDATE public.subscriptions SET panel_created_at=:at WHERE id=:id"),
            {"at": self.CREATED, "id": subscription},
        )
        session.expire_all()
        expected = next_device_reset(
            TrafficLimitStrategy.MONTH_ROLLING, self.CREATED, datetime_now()
        )
        assert (await account())["subscription"]["next_traffic_reset_at"] == expected.isoformat()

    @pytest.mark.parametrize(
        "values",
        [
            {"traffic_limit": 0},
            {"status": SubscriptionStatus.DISABLED},
            {"expire_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        ],
    )
    async def test_nothing_to_reset(self, account, add_subscription, panel, values):
        panel("DAY")
        await add_subscription(1, **{"traffic_limit_strategy": TrafficLimitStrategy.DAY, **values})
        assert (await account())["subscription"]["next_traffic_reset_at"] is None


async def test_refusals(client: httpx.AsyncClient, device, session, user_repository):
    assert (await client.get(ACCOUNT)).status_code == 401
    missing = await client.get(ACCOUNT, headers=HEADERS)
    assert missing.status_code == 404
    assert missing.json() == {"code": "NOT_FOUND", "detail": "User not found"}
    await session.execute(text("UPDATE tobevpn.linked_devices SET telegram_id=NULL"))
    assert (await client.get(ACCOUNT, headers=HEADERS)).status_code == 403

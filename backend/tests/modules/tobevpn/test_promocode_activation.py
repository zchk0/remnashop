import asyncio
import json
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from dishka import Provider, Scope, provide
from remnapy import RemnawaveSDK
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import GB_TO_BYTES
from app.core.db.models import EventOutboxEntry
from app.core.enums import AddOnType, PromocodeAvailability, PromocodeRewardType, SubscriptionStatus
from app.core.exceptions import ValidationError
from app.core.utils.time import datetime_now
from app.modules.plans.addon_repository import AddOnRepository
from app.modules.plans.dto import CreateAddOnDto
from app.modules.promocodes.dto import (
    ActivatePromocodeDto,
    CreatePromocodeDto,
    ListPromocodeTargetsDto,
)
from app.modules.promocodes.repository import PromocodeRepository
from app.modules.promocodes.usecases import ActivatePromocodeUseCase, ListPromocodeTargetsUseCase
from app.modules.settings.dto import UpdateShopSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.subscriptions.repository import SubscriptionRepository
from app.modules.subscriptions.tasks import grant_addon_task
from app.modules.subscriptions.usecases import GrantAddOnUseCase
from app.modules.tobevpn.dto import ActivateDevicePromocodeDto
from app.modules.tobevpn.exceptions import PromocodePendingError, PromocodeRefusedError
from app.modules.tobevpn.repository import DevicePromocodeRepository
from app.modules.tobevpn.usecases import (
    ActivateDevicePromocodeUseCase,
    ResumePromocodeActivationsUseCase,
)
from app.modules.users.dto import CreateUserDto
from app.modules.users.repository import UserRepository
from tests.fakes.container import make_test_container
from tests.fakes.remnawave import _user_payload, make_fake_remnawave_transport
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tobevpn.conftest import HEADERS, add_session

PATH = "/api/user/promocodes/activate"
PANEL_ID = 456
DURATION = PromocodeRewardType.DURATION
TRAFFIC = PromocodeRewardType.TRAFFIC
DEVICES = PromocodeRewardType.DEVICES


class Panel:
    """The fake panel, with a switch for calls that fail before or after they are done."""

    def __init__(self):
        self.store = {}
        self.answer, _, _ = make_fake_remnawave_transport(self.store)
        self.calls = []
        # (path or body fragment, whether the panel did it before going silent)
        self.broken = None

    async def handle(self, request):
        what = f"{request.method} {request.url.path} {request.content.decode()}"
        self.calls.append(what)
        if self.broken is not None and self.broken[0] in what:
            if self.broken[1]:
                await self.answer.handle_async_request(request)
            raise httpx.ReadTimeout("the panel is silent")
        return await self.answer.handle_async_request(request)

    def count(self, fragment):
        return sum(fragment in call for call in self.calls)

    @property
    def user(self):
        return self.store[PANEL_ID]


class PanelProvider(Provider):
    scope = Scope.APP

    def __init__(self, panel):
        super().__init__()
        self._panel = panel

    @provide
    def sdk(self) -> RemnawaveSDK:
        transport = httpx.MockTransport(self._panel.handle)
        return RemnawaveSDK(
            client=httpx.AsyncClient(transport=transport, base_url="http://fake-panel.test/api")
        )


@pytest.fixture
def panel():
    return Panel()


@pytest.fixture
async def test_container(session, config, panel):
    container = make_test_container(session, config, PanelProvider(panel))
    yield container
    await container.close()


@pytest.fixture
def add_subscription(subscription_repository, owner, panel):
    async def add(status=SubscriptionStatus.ACTIVE, *, days=10, used_gb=0, **fields):
        expire_at = datetime_now() + timedelta(days=days)
        panel.store[PANEL_ID] = _user_payload(
            user_id=PANEL_ID,
            username="owner",
            expire_at=expire_at,
            traffic_limit_bytes=100 * GB_TO_BYTES,
            hwid_device_limit=3,
        ) | {"status": status.value}
        panel.user["userTraffic"]["usedTrafficBytes"] = used_gb * GB_TO_BYTES
        values = {"traffic_limit": 100, "device_limit": 3} | fields
        return await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=owner.id,
                remnawave_user_id=PANEL_ID,
                status=status,
                expire_at=expire_at,
                url="https://panel.example/sub",
                plan_snapshot=make_plan_snapshot(),
                **values,
            )
        )

    return add


@pytest.fixture
def add_promo(session, promocode_repository):
    async def add(code, reward_type=DURATION, reward=7, *, reset=False, yearly=None, **fields):
        promo = await promocode_repository.create(
            CreatePromocodeDto(code=code, reward_type=reward_type, reward=reward, **fields)
        )
        if reset or yearly:
            await session.execute(
                text("""
                    INSERT INTO tobevpn.promo_flags(promocode_id,reset_traffic,yearly_reward_key)
                    VALUES (:id,:reset,:yearly)
                """),
                {"id": promo.id, "reset": reset, "yearly": yearly},
            )
        return promo

    return add


@pytest.fixture
def activate(client, device):
    async def send(code, request_id=None, **options):
        return await client.post(
            PATH,
            json={"code": code, "request_id": str(request_id or uuid4())},
            headers=options.get("headers", HEADERS),
        )

    return send


@pytest.fixture
def resume(test_container, session):
    async def run(*, due=True):
        if due:
            await session.execute(
                text("""UPDATE tobevpn.promocode_activations SET next_retry_at=now()-interval '1 h'
                         WHERE next_retry_at IS NOT NULL""")
            )
        async with test_container() as request:
            await (await request.get(ResumePromocodeActivationsUseCase)).system()

    return run


async def rows(session):
    result = await session.execute(text("SELECT * FROM tobevpn.promocode_activations ORDER BY id"))
    return [SimpleNamespace(**row) for row in result.mappings()]


async def mirrored(session):
    return await session.scalar(text("SELECT count(*) FROM public.promocode_activations"))


async def events(session, name):
    found = await session.scalars(select(EventOutboxEntry).order_by(EventOutboxEntry.id))
    return [entry.payload for entry in found if entry.event_type == name]


def assert_refused(
    response,
    code="PROMOCODE_INVALID",
    message="Promocode is invalid, unavailable, or already activated",
):
    assert response.status_code == 400, response.text
    ru = response.json()["detail"]["translations"]["ru"]
    assert any("а" <= c <= "я" for c in ru.lower())
    if code == "PROMOCODE_DISCOUNT_NOT_BETTER":
        assert ru == "Промокод не применён. Ваша текущая скидка больше."
    assert response.json() == {
        "code": code,
        "detail": {"code": code, "message": ru, "translations": {"ru": ru, "en": message}},
    }


def assert_pending(response):
    assert response.status_code == 503, response.text
    assert response.json() == {
        "code": "PROMOCODE_TIMEOUT",
        "detail": "Activation not confirmed. Retry with the same request_id.",
    }


async def test_deleted_code_keeps_history_and_replays_the_original_request(
    session, activate, add_promo, owner, promocode_repository
):
    promo = await add_promo("ONCE", PromocodeRewardType.PURCHASE_DISCOUNT, 15)
    request_id = uuid4()
    first = await activate("ONCE", request_id)
    assert first.status_code == 200
    await promocode_repository.delete(promo.id)
    await add_promo("ONCE", PromocodeRewardType.PURCHASE_DISCOUNT, 25)

    again = await activate("ONCE", request_id)
    assert again.status_code == 200
    assert again.json() == first.json()
    history, total = await DevicePromocodeRepository(session).list_applied(
        owner.id, limit=10, offset=0
    )
    assert total == 1
    assert (history[0].promocode_id, history[0].code, history[0].reward) == (promo.id, "ONCE", 15)


async def test_days_are_added_once_for_one_request(
    session, activate, add_subscription, add_promo, subscription_repository, panel
):
    before = await add_subscription()
    await add_promo("DAYS7")
    request_id = uuid4()

    first = await activate(" days7 ", request_id)
    again = await activate("DAYS7", request_id)

    assert first.status_code == again.status_code == 200, first.text
    assert first.json() == again.json()
    assert first.json() == {
        "success": True,
        "data": {
            "request_id": str(request_id),
            "code": "DAYS7",
            "reward_type": "DURATION",
            "reward": 7,
            "reset_traffic": False,
            "plan_snapshot": None,
        },
    }
    after = await subscription_repository.get_by_id(before.id)
    assert abs(after.expire_at - before.expire_at - timedelta(days=7)) < timedelta(seconds=1)
    assert panel.count("reset-traffic") == 0
    [row] = await rows(session)
    assert (row.status, row.target_subscription_id, row.next_retry_at) == (
        "APPLIED",
        before.id,
        None,
    )
    assert await mirrored(session) == 1
    assert len(await events(session, "PromocodeActivatedEvent")) == 1
    # no money changed hands: the customer isn't told about a payment
    [renewed] = await events(session, "SubscriptionRenewedEvent")
    assert renewed["payment_key"] is None


async def test_a_used_code_is_refused_under_a_new_request(activate, add_subscription, add_promo):
    await add_subscription()
    await add_promo("ONCE")
    assert (await activate("ONCE")).status_code == 200
    assert_refused(
        await activate("ONCE"), "PROMOCODE_ALREADY_ACTIVATED", "Promocode already activated"
    )


@pytest.mark.parametrize("other", ["code", "customer"])
async def test_a_request_id_belongs_to_one_activation(
    session, activate, add_subscription, add_promo, add_user, other
):
    await add_subscription()
    await add_promo("FIRST")
    await add_promo("SECOND")
    request_id = uuid4()
    assert (await activate("FIRST", request_id)).status_code == 200
    if other == "customer":
        await add_user(777, "stranger")
        await add_session(session, "other-device", "other-token")
        await session.execute(
            text("""INSERT INTO tobevpn.linked_devices
                           (device_id,telegram_id,anon_traffic_bytes,platform)
                    VALUES('other-device',777,0,'android')""")
        )
        headers = {"Authorization": "Bearer other-token"}
        response = await activate("FIRST", request_id, headers=headers)
    else:
        response = await activate("SECOND", request_id)
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "PROMOCODE_REQUEST_ID_CONFLICT",
        "message": "request_id was already used for another promocode activation",
    }


@pytest.mark.parametrize(
    ("status", "days", "trial"),
    [
        (SubscriptionStatus.LIMITED, 10, False),
        (SubscriptionStatus.EXPIRED, -90, False),
        (SubscriptionStatus.EXPIRED, -90, True),
    ],
)
async def test_a_gift_prolongs_and_zeroes_the_traffic(
    session,
    activate,
    add_subscription,
    add_promo,
    owner,
    panel,
    subscription_repository,
    status,
    days,
    trial,
):
    subscription = await add_subscription(status, days=days, used_gb=100, is_trial=trial)
    gift = await add_promo("GIFT", reward=21, reset=True, yearly="big")
    assert_refused(await activate("GIFT"))
    await session.execute(
        text("""INSERT INTO tobevpn.yearly_reward_grants(user_id,campaign_year,promocode_id)
                VALUES(:user,2026,:promo)"""),
        {"user": owner.id, "promo": gift.id},
    )

    started = datetime_now()
    response = await activate("GIFT")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["reset_traffic"] is True
    assert panel.user["userTraffic"]["usedTrafficBytes"] == 0
    assert panel.count("reset-traffic") == 1
    after = await subscription_repository.get_by_id(subscription.id)
    assert after.status is SubscriptionStatus.ACTIVE
    assert after.is_trial is trial
    assert after.plan_snapshot.plan_id == subscription.plan_snapshot.plan_id
    assert after.device_limit == subscription.device_limit
    assert after.traffic_limit == subscription.traffic_limit
    start = after.expire_at - timedelta(days=21)
    assert max(subscription.expire_at, started) - timedelta(seconds=1) <= start
    assert start <= max(subscription.expire_at, datetime_now()) + timedelta(seconds=1)
    assert_refused(
        await activate("GIFT"), "PROMOCODE_ALREADY_ACTIVATED", "Promocode already activated"
    )


async def test_a_reset_the_panel_refused_is_repeated_without_the_days(
    session, activate, resume, add_subscription, add_promo, panel, subscription_repository
):
    before = await add_subscription(used_gb=50)
    await add_promo("RESET", reset=True)
    request_id = uuid4()
    panel.broken = ("reset-traffic", False)

    assert_pending(await activate("RESET", request_id))
    [row] = await rows(session)
    assert row.status == "REQUIRES_REVIEW"
    assert row.next_retry_at is not None
    assert "silent" not in row.last_error
    # a name the old service knows, or it fails on the row after a rollback
    assert row.remote_action == "UPDATE_SUBSCRIPTION"

    panel.broken = None
    await resume()
    assert (await rows(session))[0].status == "APPLIED"
    assert panel.user["userTraffic"]["usedTrafficBytes"] == 0
    after = await subscription_repository.get_by_id(before.id)
    assert abs(after.expire_at - before.expire_at - timedelta(days=7)) < timedelta(seconds=1)
    assert (await activate("RESET", request_id)).status_code == 200


@pytest.mark.parametrize("is_done", [False, True])
@pytest.mark.parametrize("by_worker", [False, True])
async def test_a_silent_panel_gives_the_days_once(
    session,
    activate,
    resume,
    add_subscription,
    add_promo,
    panel,
    subscription_repository,
    is_done,
    by_worker,
):
    before = await add_subscription()
    await add_promo("DAYS7")
    await add_promo("NEXT")
    request_id = uuid4()
    panel.broken = ("PATCH /api/users", is_done)
    assert_pending(await activate("DAYS7", request_id))
    assert await mirrored(session) == 0
    # one unsettled activation at a time, and the code stays taken
    assert_refused(await activate("NEXT"))
    assert_refused(await activate("DAYS7"))

    panel.broken = None
    if by_worker:
        await resume()
    # the customer pressing again doesn't wait for the worker's turn
    assert (await activate("DAYS7", request_id)).status_code == 200
    after = await subscription_repository.get_by_id(before.id)
    assert abs(after.expire_at - before.expire_at - timedelta(days=7)) < timedelta(seconds=1)
    assert await mirrored(session) == 1
    assert len(await events(session, "PromocodeActivatedEvent")) == 1
    assert len(await events(session, "SubscriptionRenewedEvent")) == 1


async def test_a_running_attempt_is_left_alone(
    session, activate, resume, add_subscription, add_promo, panel
):
    await add_subscription()
    await add_promo("DAYS7")
    request_id = uuid4()
    panel.broken = ("PATCH /api/users", False)
    assert_pending(await activate("DAYS7", request_id))
    panel.broken = None
    # as an attempt in progress looks
    await session.execute(
        text("""UPDATE tobevpn.promocode_activations
                   SET last_error=NULL,next_retry_at=now()+interval '2 min'""")
    )
    calls = len(panel.calls)
    assert_pending(await activate("DAYS7", request_id))
    await resume(due=False)
    assert len(panel.calls) == calls
    # its process died: the lease runs out
    await resume()
    assert (await rows(session))[0].status == "APPLIED"


async def test_the_worker_gives_up_after_eight_attempts(
    session, activate, resume, add_subscription, add_promo, panel
):
    await add_subscription()
    await add_promo("DAYS7")
    request_id = uuid4()
    panel.broken = ("PATCH /api/users", False)
    assert_pending(await activate("DAYS7", request_id))
    for _ in range(7):
        [row] = await rows(session)
        assert row.next_retry_at is not None
        await resume()
    [row] = await rows(session)
    assert (row.status, row.attempt_count, row.next_retry_at) == ("REQUIRES_REVIEW", 8, None)
    panel.broken = None
    await resume()
    assert_refused(await activate("DAYS7", request_id))
    assert await mirrored(session) == 0


@pytest.mark.parametrize("status", ["PENDING", "FAILED", "REQUIRES_REVIEW"])
async def test_reservations_of_the_old_service_are_not_touched(
    session, activate, resume, add_subscription, add_promo, owner, panel, status
):
    await add_subscription()
    promo = await add_promo("OLD")
    request_id = uuid4()
    await session.execute(
        text("""INSERT INTO tobevpn.promocode_activations
                       (promocode_id,user_id,request_id,status,remote_action,code_snapshot,
                        reward_type_snapshot,reward_snapshot,next_retry_at)
                VALUES(:promo,:user,:request,CAST(:status AS varchar),'UPDATE_SUBSCRIPTION',
                       'OLD','DURATION',7,CASE WHEN CAST(:status AS varchar)='PENDING'
                                               THEN now()-interval '1 h' END)"""),
        {"promo": promo.id, "user": owner.id, "request": request_id, "status": status},
    )
    await resume(due=False)
    response = await activate("OLD", request_id)
    if status == "PENDING":
        assert_pending(response)
    else:
        assert_refused(response)
    assert (await rows(session))[0].status == status
    assert panel.calls == []


@pytest.mark.parametrize(
    ("reward_type", "field", "column", "total"),
    [
        (TRAFFIC, "trafficLimitBytes", "effective_traffic_limit", 105),
        (DEVICES, "hwidDeviceLimit", "effective_device_limit", 8),
    ],
)
@pytest.mark.parametrize("is_catalogued", [False, True])
async def test_traffic_and_devices(
    client,
    session,
    activate,
    resume,
    add_subscription,
    add_promo,
    subscription_repository,
    panel,
    reward_type,
    field,
    column,
    total,
    is_catalogued,
):
    subscription = await add_subscription()
    if is_catalogued:
        addon = await AddOnRepository(session).create(
            CreateAddOnDto(
                type=AddOnType(reward_type.value), name="extra", amount=5, base_price=Decimal(1)
            )
        )
        await add_promo("MORE", reward_type, None, reward_addon_id=addon.id)
    else:
        await add_promo("MORE", reward_type, 5)
    request_id = uuid4()
    panel.broken = ("PATCH /api/users", True)
    assert_pending(await activate("MORE", request_id))
    panel.broken = None
    await resume()

    response = await activate("MORE", request_id)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["reward"] == 5
    after = await subscription_repository.get_by_id(subscription.id)
    assert getattr(after, column) == total
    account = await client.get("/api/subscription/current-plan", headers=HEADERS)
    shown = account.json()["data"]["subscription"]
    assert shown["traffic_limit" if reward_type is TRAFFIC else "device_limit"] == total
    unit = GB_TO_BYTES if reward_type is TRAFFIC else 1
    assert panel.user[field] == total * unit


async def test_a_plan_is_given_with_its_name(
    activate, resume, add_promo, add_plan, owner, subscription_repository, panel, session
):
    plan_id = await add_plan("Gift plan")
    await add_promo(
        "PLAN",
        PromocodeRewardType.SUBSCRIPTION,
        None,
        reward_plan_id=plan_id,
        reward_duration_days=30,
    )
    request_id = uuid4()
    panel.broken = ("POST /api/users", False)
    assert_pending(await activate("PLAN", request_id))
    panel.broken = None
    await resume()
    response = await activate("PLAN", request_id)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["plan_snapshot"] == {"name": "Gift plan", "duration": 30}
    [subscription] = await subscription_repository.get_live_by_user(owner.id)
    assert subscription.plan_snapshot.plan_id == plan_id
    [purchased] = await events(session, "SubscriptionPurchasedEvent")
    assert purchased["payment_key"] is None


async def _has_trial(session, user_id):
    return await session.scalar(
        text("SELECT is_trial_available FROM users WHERE id=:id"), {"id": user_id}
    )


async def test_a_trial_from_a_code_is_the_customers_only_one(
    session, activate, add_promo, add_plan, owner
):
    plan_id = await add_plan("Trial", trial=True)
    for code in ("TRIAL1", "TRIAL2"):
        await add_promo(
            code,
            PromocodeRewardType.SUBSCRIPTION,
            None,
            reward_plan_id=plan_id,
            reward_duration_days=3,
        )
    assert await _has_trial(session, owner.id)

    response = await activate("TRIAL1")

    assert response.status_code == 200, response.text
    assert not await _has_trial(session, owner.id)
    assert_refused(await activate("TRIAL2"), "PLAN_NOT_AVAILABLE", "Reward plan is not available")


async def test_a_trial_that_was_not_given_is_still_available(
    session, activate, resume, add_promo, add_plan, owner, panel
):
    plan_id = await add_plan("Trial", trial=True)
    await add_promo(
        "TRIAL",
        PromocodeRewardType.SUBSCRIPTION,
        None,
        reward_plan_id=plan_id,
        reward_duration_days=3,
    )
    panel.broken = ("POST /api/users", False)
    assert_pending(await activate("TRIAL"))
    assert not await _has_trial(session, owner.id)
    panel.broken = None
    await SettingsRepository(session).update_shop_settings(
        UpdateShopSettingsDto(
            max_active_subscriptions=0, fields_set=frozenset({"max_active_subscriptions"})
        )
    )
    await resume()

    assert await rows(session) == []
    assert await _has_trial(session, owner.id)


@pytest.mark.parametrize(
    ("reward_type", "field"),
    [
        (PromocodeRewardType.PERSONAL_DISCOUNT, "personal_discount"),
        (PromocodeRewardType.PURCHASE_DISCOUNT, "purchase_discount"),
    ],
)
async def test_discounts_need_no_panel(
    session, activate, add_promo, owner, user_repository, panel, reward_type, field
):
    promo = await add_promo("SALE", reward_type, 15)
    await add_promo("LESS", reward_type, 10)
    assert (await activate("SALE")).status_code == 200
    assert_refused(
        await activate("LESS"),
        "PROMOCODE_DISCOUNT_NOT_BETTER",
        "Your current discount is already higher",
    )
    user = await user_repository.find_by_id(owner.id)
    assert getattr(user, field) == 15
    assert getattr(user, f"{field}_promocode_id") == promo.id
    assert [row.status for row in await rows(session)] == ["APPLIED"]
    assert await mirrored(session) == 1
    assert panel.calls == []


@pytest.mark.parametrize(
    ("status", "days", "used_gb", "reset", "yearly", "trial", "is_taken"),
    [
        (SubscriptionStatus.ACTIVE, 5, 0, False, None, True, True),
        (SubscriptionStatus.EXPIRED, -5, 0, False, None, True, True),
        (SubscriptionStatus.ACTIVE, 5, 0, True, "gift", True, True),
        (SubscriptionStatus.LIMITED, 5, 100, True, "gift", True, True),
        (SubscriptionStatus.EXPIRED, -5, 10, False, None, False, True),
        (SubscriptionStatus.EXPIRED, -5, 100, False, None, False, False),
        (SubscriptionStatus.EXPIRED, -5, 100, True, None, False, True),
        (SubscriptionStatus.LIMITED, 5, 100, False, None, False, False),
        (SubscriptionStatus.LIMITED, 5, 100, True, None, False, True),
        (SubscriptionStatus.DISABLED, 5, 0, False, None, False, False),
    ],
)
async def test_which_subscriptions_take_days(
    session,
    activate,
    add_subscription,
    add_promo,
    owner,
    subscription_repository,
    status,
    days,
    used_gb,
    reset,
    yearly,
    trial,
    is_taken,
):
    before = await add_subscription(status, days=days, used_gb=used_gb, is_trial=trial)
    promo = await add_promo("DAYS7", reset=reset, yearly=yearly)
    if yearly:
        await session.execute(
            text("INSERT INTO tobevpn.yearly_reward_grants VALUES(:user,2026,:promo)"),
            {"user": owner.id, "promo": promo.id},
        )
    response = await activate("DAYS7")
    after = await subscription_repository.get_by_id(before.id)
    if is_taken:
        assert response.status_code == 200, response.text
        assert after.expire_at > max(before.expire_at, datetime_now()) + timedelta(days=6, hours=23)
        assert after.is_trial is trial
    else:
        assert_refused(response, "PROMOCODE_NOT_AVAILABLE", "Active subscription required")
        assert after.expire_at == before.expire_at
        assert await rows(session) == []


async def test_a_silent_panel_does_not_make_a_code_invalid(
    session, activate, add_subscription, add_promo, panel
):
    await add_subscription(SubscriptionStatus.EXPIRED, days=-5)
    await add_promo("DAYS7")
    panel.broken = ("GET /api/users", False)
    assert_pending(await activate("DAYS7"))
    assert await rows(session) == []
    panel.broken = None
    assert (await activate("DAYS7")).status_code == 200


async def test_codes_that_are_not_for_this_customer(
    session, activate, add_subscription, add_promo, add_user, promocode_repository
):
    await add_subscription()
    stranger = await add_user(555, "stranger")
    await add_promo("EXPIRED", expires_at=datetime_now() - timedelta(days=1))
    await add_promo(
        "OTHERS", availability=PromocodeAvailability.ALLOWED, allowed_user_ids=[stranger.id]
    )
    full = await add_promo("FULL", max_activations=1)
    await promocode_repository.add_activation(full.id, stranger.id, None)
    await add_promo("PLANS", allowed_plan_ids=[987654])
    taken = len(await rows(session))
    for code in ("", "N" * 200, "NOPE"):
        assert_refused(await activate(code), "PROMOCODE_NOT_FOUND", "Promocode not found")
    assert_refused(await activate("EXPIRED"), "PROMOCODE_EXPIRED", "Promocode expired")
    assert_refused(await activate("OTHERS"))
    assert_refused(await activate("FULL"), "PROMOCODE_NOT_AVAILABLE", "Activation limit reached")
    assert_refused(
        await activate("PLANS"),
        "PROMOCODE_PLAN_NOT_ALLOWED",
        "Promocode is not valid for this plan",
    )
    assert len(await rows(session)) == taken


async def test_missing_subscription_has_a_specific_refusal(activate, add_promo, owner):
    await add_promo("DAYS")
    assert_refused(
        await activate("DAYS"), "PROMOCODE_NOT_AVAILABLE", "Active subscription required"
    )


async def test_unlimited_resources_take_nothing(session, activate, add_subscription, add_promo):
    await add_subscription(traffic_limit=0, device_limit=0)
    await add_promo("GB", TRAFFIC, 5)
    await add_promo("PHONES", DEVICES, 1)
    assert_refused(await activate("GB"), "PROMOCODE_NOT_AVAILABLE", "Already unlimited")
    assert_refused(await activate("PHONES"), "PROMOCODE_NOT_AVAILABLE", "Already unlimited")
    assert await rows(session) == []


async def test_a_blocked_customer_activates_nothing(
    session, activate, add_subscription, add_promo, owner
):
    await add_subscription()
    await add_promo("DAYS7")
    await session.execute(
        text("UPDATE public.users SET is_blocked=true WHERE id=:id"), {"id": owner.id}
    )
    session.expire_all()
    assert_refused(await activate("DAYS7"))
    assert await rows(session) == []


async def test_a_code_survives_a_subscription_that_vanished(
    session, activate, resume, add_subscription, add_promo, panel, subscription_repository
):
    subscription = await add_subscription()
    await add_promo("GB", TRAFFIC, 5)
    panel.broken = ("PATCH /api/users", False)
    assert_pending(await activate("GB"))
    panel.broken = None
    await subscription_repository.mark_deleted(subscription.id)
    await resume()
    assert await rows(session) == []


async def test_a_started_reward_is_never_given_back(
    session, activate, resume, add_subscription, add_promo, panel, subscription_repository
):
    subscription = await add_subscription()
    await add_promo("DAYS7")
    panel.broken = ("PATCH /api/users", True)
    assert_pending(await activate("DAYS7"))
    panel.broken = None
    await subscription_repository.mark_deleted(subscription.id)
    await resume()
    [row] = await rows(session)
    assert (row.status, row.next_retry_at) == ("REQUIRES_REVIEW", None)


async def test_the_answer_comes_before_the_app_hangs_up(
    session, activate, add_subscription, add_promo, panel, monkeypatch
):
    monkeypatch.setattr(
        "app.modules.tobevpn.usecases.activate_device_promocode._ANSWER_TIMEOUT_S", 0.5
    )
    monkeypatch.setattr(
        "app.modules.tobevpn.usecases.activate_device_promocode._MIN_ATTEMPT_S", 0.1
    )
    await add_subscription()
    await add_promo("DAYS7")
    handle = panel.handle

    async def hang(request):
        await asyncio.sleep(30)

    panel.handle = hang
    request_id = uuid4()
    async with asyncio.timeout(5):
        assert_pending(await activate("DAYS7", request_id))
    [row] = await rows(session)
    assert row.last_error == "TimeoutError"
    panel.handle = handle


async def test_requests_the_apps_never_send(client, device, owner, add_user):
    request_id = str(uuid4())
    assert (
        await client.post(PATH, json={"code": "A", "request_id": request_id})
    ).status_code == 401
    for body in ({"code": "A"}, {"code": "A", "request_id": "1"}, {"request_id": request_id}):
        response = await client.post(PATH, json=body, headers=HEADERS)
        assert response.status_code == 422
        assert response.json()["code"] == "REQUEST_INVALID"


async def test_an_unknown_customer(client, device):
    body = {"code": "A", "request_id": str(uuid4())}
    response = await client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["code"] == "USER_NOT_FOUND"


async def test_guessing_is_limited(activate, owner):
    for _ in range(10):
        assert_refused(await activate("GUESS"), "PROMOCODE_NOT_FOUND", "Promocode not found")
    response = await activate("GUESS")
    assert response.status_code == 429
    assert response.json()["code"] == "RATE_LIMITED"


async def test_the_bot_zeroes_the_traffic_of_a_gift_too(
    test_container, add_subscription, add_promo, owner, panel, subscription_repository
):
    subscription = await add_subscription(SubscriptionStatus.LIMITED, used_gb=100)
    await add_promo("PLAIN")
    await add_promo("RESET", reset=True)
    async with test_container() as request:
        targets = await request.get(ListPromocodeTargetsUseCase)
        assert await targets(owner, ListPromocodeTargetsDto(code="PLAIN")) == []
        [offered] = await targets(owner, ListPromocodeTargetsDto(code="RESET"))
        assert offered.id == subscription.id
        activate = await request.get(ActivatePromocodeUseCase)
        await activate(
            owner, ActivatePromocodeDto(code="RESET", target_subscription_id=subscription.id)
        )
    assert panel.user["userTraffic"]["usedTrafficBytes"] == 0
    after = await subscription_repository.get_by_id(subscription.id)
    assert after.status is SubscriptionStatus.ACTIVE


async def test_the_bot_gives_traffic_without_a_catalogue_addon(
    test_container, add_subscription, add_promo, owner, panel, subscription_repository, monkeypatch
):
    """The codes carried over from the old shop name an amount and no add-on."""
    subscription = await add_subscription()
    await add_promo("GB", TRAFFIC, 5)
    sent = []

    async def kiq(**message):
        sent.append(message)

    monkeypatch.setattr(grant_addon_task, "kiq", kiq)
    async with test_container() as request:
        activate = await request.get(ActivatePromocodeUseCase)
        await activate(
            owner, ActivatePromocodeDto(code="GB", target_subscription_id=subscription.id)
        )
        [message] = sent
        run = grant_addon_task.original_func.__dishka_orig_func__
        grant = await request.get(GrantAddOnUseCase)
        # a redelivered message lands once
        await run(**json.loads(json.dumps(message)), use_case=grant)
        await run(**json.loads(json.dumps(message)), use_case=grant)
    after = await subscription_repository.get_by_id(subscription.id)
    assert after.effective_traffic_limit == 105
    assert panel.user["trafficLimitBytes"] == 105 * GB_TO_BYTES


@pytest.mark.parametrize("rival", ["repeat", "other_request", "bot"])
async def test_parallel_requests_spend_a_code_once(engine, config, panel, rival):
    """Real transactions on separate connections, so everything is removed by hand."""
    sessions = [AsyncSession(engine, expire_on_commit=False) for _ in range(3)]
    setup = sessions[0]
    panel.store[PANEL_ID] = _user_payload(
        user_id=PANEL_ID, username="race", expire_at=datetime_now() + timedelta(days=10)
    )
    user = await UserRepository(setup).create(CreateUserDto(name="race", telegram_id=987001))
    subscriptions = SubscriptionRepository(setup)
    before = await subscriptions.create(
        CreateSubscriptionDto(
            user_id=user.id,
            remnawave_user_id=PANEL_ID,
            status=SubscriptionStatus.ACTIVE,
            expire_at=datetime_now() + timedelta(days=10),
            url="https://panel.example/race",
            plan_snapshot=make_plan_snapshot(),
            traffic_limit=100,
            device_limit=3,
        )
    )
    promo = await PromocodeRepository(setup).create(
        CreatePromocodeDto(code="RACE", reward_type=DURATION, reward=7)
    )
    await setup.commit()
    containers = [make_test_container(s, config, PanelProvider(panel)) for s in sessions[1:]]
    request_id = uuid4()

    async def by_app(container, request_id):
        async with container() as request:
            use_case = await request.get(ActivateDevicePromocodeUseCase)
            await use_case.execute(
                ActivateDevicePromocodeDto(telegram_id=987001, code="RACE", request_id=request_id)
            )

    async def by_bot(container):
        async with container() as request:
            use_case = await request.get(ActivatePromocodeUseCase)
            await use_case(
                user, ActivatePromocodeDto(code="RACE", target_subscription_id=before.id)
            )

    try:
        second = (
            by_bot(containers[1])
            if rival == "bot"
            else by_app(containers[1], request_id if rival == "repeat" else uuid4())
        )
        results = await asyncio.gather(
            by_app(containers[0], request_id), second, return_exceptions=True
        )
        failures = [result for result in results if result is not None]
        # a repeat may find the first attempt done or still running
        assert len(failures) == 1 or (rival == "repeat" and not failures)
        for failure in failures:
            assert isinstance(
                failure, (PromocodePendingError, PromocodeRefusedError, ValidationError)
            ), repr(failure)
        await setup.rollback()
        setup.expire_all()
        after = await subscriptions.get_by_id(before.id)
        assert abs(after.expire_at - before.expire_at - timedelta(days=7)) < timedelta(seconds=1)
        counts = "SELECT count(*) FROM {}.promocode_activations WHERE promocode_id=:id"
        for schema in ("public", "tobevpn"):
            found = await setup.scalar(text(counts.format(schema)), {"id": promo.id})
            assert found == 1
    finally:
        for container in containers:
            await container.close()
        for item in sessions:
            await item.rollback()
        for statement in (
            "DELETE FROM public.event_outbox",
            "DELETE FROM public.subscription_purchase_idempotency",
            "DELETE FROM tobevpn.promocode_activations",
            "DELETE FROM public.promocode_activations",
            "DELETE FROM public.promocodes",
            "DELETE FROM public.subscriptions",
            "DELETE FROM public.users",
        ):
            await setup.execute(text(statement))
        await setup.commit()
        for item in sessions:
            await item.close()

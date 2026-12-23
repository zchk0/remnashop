import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from loguru import logger
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.uow import UnitOfWork
from app.core.enums import SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.tobevpn.exceptions import PushTokenConflictError
from app.modules.tobevpn.fcm import FcmClient, _retry_after
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from app.modules.tobevpn.push_repository import DevicePushRepository
from app.modules.tobevpn.usecases import (
    PruneDeviceNotificationsUseCase,
    PublishDueNotificationsUseCase,
    SendDevicePushesUseCase,
)
from tests.modules.subscriptions.factories import make_plan_snapshot

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
ACCOUNT = json.dumps(
    {
        "project_id": "app-project",
        "client_email": "sender@app-project.example",
        "private_key": PEM,
        "private_key_id": "key-1",
    }
)


class Google:
    """Answers are keyed by the push token; the rest is accepted."""

    def __init__(self):
        self.answers = {}
        self.sent = []
        self.oauth = []
        self.oauth_status = 200

    async def __call__(self, request):
        await asyncio.sleep(0)
        if request.url.host == "oauth2.googleapis.com":
            self.oauth.append(dict(httpx.QueryParams(request.content.decode())))
            body = {"access_token": f"bearer-{len(self.oauth)}", "expires_in": 3600}
            return httpx.Response(self.oauth_status, json=body)
        assert request.url.path == "/v1/projects/app-project/messages:send"
        message = json.loads(request.content)["message"]
        self.sent.append((request.headers["authorization"], message))
        answer = self.answers.get(message["token"], httpx.Response(200, json={}))
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def tokens(self):
        return sorted(message["token"] for _, message in self.sent)


@pytest.fixture
def google():
    return Google()


def make_config(config, account=ACCOUNT, handler="worker"):
    device = config.tobevpn.model_copy(
        update={"fcm_service_account_json": SecretStr(account), "push_handler": handler}
    )
    return config.model_copy(update={"tobevpn": device})


@pytest.fixture
def make_worker(session, config, google):
    def make(session=session, **options):
        settings = make_config(config, **options)
        uow = UnitOfWork(session)
        pushes = DevicePushRepository(session)
        notifications = DeviceNotificationRepository(session)
        fcm = FcmClient(httpx.AsyncClient(transport=httpx.MockTransport(google)), settings)
        return SimpleNamespace(
            publish=PublishDueNotificationsUseCase(notifications, pushes, settings, uow).system,
            send=SendDevicePushesUseCase(pushes, fcm, settings, uow).system,
            prune=PruneDeviceNotificationsUseCase(notifications, settings, uow).system,
            fcm=fcm,
        )

    return make


async def add_device(session, name, telegram_id=None, *, verified=None, platform="android"):
    """Its push token is its name."""
    await session.execute(
        text("""
            INSERT INTO tobevpn.device_sessions
                   (device_id,access_token_hash,refresh_token_hash,access_expires_at,
                    refresh_expires_at,platform,verified_telegram_id,push_token)
            VALUES (:name,:access,:refresh,now(),now()+interval '1 day',:platform,:verified,:name)
        """),
        {
            "name": name,
            "access": f"a-{name}",
            "refresh": f"r-{name}",
            "platform": platform,
            "verified": telegram_id if verified is None else verified,
        },
    )
    await session.execute(
        text(
            "INSERT INTO tobevpn.linked_devices(device_id,telegram_id,anon_traffic_bytes,platform)"
            " VALUES (:name,:telegram_id,0,:platform)"
        ),
        {"name": name, "telegram_id": telegram_id, "platform": platform},
    )


async def schedule(session, audience="ALL", *, due="now()-interval '1 second'", **options):
    item = uuid4()
    action = options.pop("action", None)
    narrow = options.get("guests_only") or options.get("telegram_linked_only")
    delivery = {
        "audience": audience,
        "plan_id": None,
        "is_public": audience == "ALL" and not narrow,
        "guests_only": False,
        "telegram_linked_only": False,
        "queue_push": True,
        **options,
    }
    await session.execute(
        text(f"""
            INSERT INTO tobevpn.tobevpn_notifications
                   (id,title,body,action,is_public,guests_only,scheduled_delivery,
                    published_at,expires_at)
            VALUES (:id,'News',:body,:action,false,false,CAST(:delivery AS jsonb),
                    {due},{due}+interval '30 days')
        """),
        {"id": item, "body": "ж" * 200, "action": action, "delivery": json.dumps(delivery)},
    )
    return item


async def column(session, query, **params):
    return sorted((await session.scalars(text(query), params)).all())


async def queue(session):
    return await column(session, "SELECT device_id FROM tobevpn.tobevpn_push_deliveries")


async def make_due(session):
    await session.execute(
        text("UPDATE tobevpn.tobevpn_push_deliveries SET available_at=now()-interval '1 second'")
    )


async def test_scheduled_announcement_is_published_once(session, make_worker, google):
    await add_device(session, "phone")
    worker = make_worker()
    later = await schedule(session, due="now()+interval '1 hour'")
    item = await schedule(session, action="year_summary")
    before = datetime_now()
    await worker.publish()
    await worker.publish()
    row = (
        await session.execute(
            text("SELECT * FROM tobevpn.tobevpn_notifications WHERE id=:id"), {"id": item}
        )
    ).one()
    assert (row.is_public, row.guests_only, row.scheduled_delivery) == (True, False, None)
    assert before <= row.published_at <= datetime_now()
    assert row.expires_at - row.published_at == timedelta(days=30)
    assert await column(
        session,
        "SELECT id FROM tobevpn.tobevpn_notifications WHERE scheduled_delivery IS NOT NULL",
    ) == [later]
    assert await queue(session) == ["phone"]

    await worker.send()
    await worker.send()
    [(bearer, message)] = google.sent
    assert bearer == "Bearer bearer-1"
    ttl = int(message["android"].pop("ttl").removesuffix("s"))
    assert 86_390 < ttl <= 86_400
    assert message == {
        "token": "phone",
        "notification": {"title": "News", "body": "ж" * 180},
        "data": {"notification_id": str(item), "action": "year_summary"},
        "android": {"notification": {"channel_id": "tobevpn_announcements", "tag": str(item)}},
    }
    assert await queue(session) == []
    [asked] = google.oauth
    claims = jwt.decode(
        asked["assertion"],
        KEY.public_key(),
        algorithms=["RS256"],
        audience="https://oauth2.googleapis.com/token",
    )
    assert claims["iss"] == "sender@app-project.example"
    assert claims["scope"] == "https://www.googleapis.com/auth/firebase.messaging"
    assert jwt.get_unverified_header(asked["assertion"])["kid"] == "key-1"


async def test_silent_announcement_has_no_push(session, make_worker, google):
    await add_device(session, "phone")
    worker = make_worker()
    await schedule(session, queue_push=False)
    await worker.publish()
    await worker.send()
    assert google.sent == []


async def test_the_old_service_keeps_the_queue_until_switched(session, make_worker, google):
    await add_device(session, "phone")
    await schedule(session)
    waiting = make_worker(handler="device")
    await waiting.publish()
    assert await queue(session) == []
    await make_worker().publish()
    await waiting.send()
    assert google.sent == [] and await queue(session) == ["phone"]
    # published without Firebase, the queue waits for the key
    for account in ("", "{}", "not json"):
        await make_worker(account=account).send()
    assert google.sent == [] and await queue(session) == ["phone"]


async def add_customers(add_user, subscription_repository, session):
    """One customer per state, each with a phone named after it."""
    states = {
        "active": (SubscriptionStatus.ACTIVE, False, 1),
        "other-plan": (SubscriptionStatus.ACTIVE, False, 2),
        "trial": (SubscriptionStatus.ACTIVE, True, 1),
        "expired": (SubscriptionStatus.EXPIRED, False, 1),
        "none": None,
        "blocked": (SubscriptionStatus.ACTIVE, False, 1),
    }
    ids = {}
    for number, (name, state) in enumerate(states.items(), start=1000):
        user = await add_user(number, name)
        ids[user.id] = name
        await add_device(session, name, number)
        if state is None:
            continue
        status, is_trial, plan_id = state
        await subscription_repository.create(
            CreateSubscriptionDto(
                user_id=user.id,
                remnawave_user_id=number,
                status=status,
                url=f"https://sub.example/{number}",
                is_trial=is_trial,
                traffic_limit=0,
                device_limit=0,
                expire_at=datetime_now() + timedelta(days=30),
                plan_snapshot=make_plan_snapshot(plan_id=plan_id),
            )
        )
    await session.execute(text("UPDATE users SET is_blocked=true WHERE name='blocked'"))
    return ids


@pytest.mark.parametrize(
    ("audience", "options", "expected"),
    [
        ("SUBSCRIBED", {}, {"active", "other-plan", "trial"}),
        ("AVAILABLE_TASKS", {}, {"active", "other-plan", "trial"}),
        ("PLAN", {"plan_id": 1}, {"active", "trial"}),
        ("PLAN", {"plan_id": 2}, {"other-plan"}),
        ("TRIAL", {}, {"trial"}),
        ("EXPIRED", {}, {"expired"}),
        ("UNSUBSCRIBED", {}, {"none"}),
        (
            "ALL",
            {"telegram_linked_only": True},
            {"active", "other-plan", "trial", "expired", "none"},
        ),
    ],
)
async def test_addressed_audiences(
    session, make_worker, google, add_user, subscription_repository, audience, options, expected
):
    names = await add_customers(add_user, subscription_repository, session)
    await add_device(session, "guest")
    item = await schedule(session, audience, **options)
    worker = make_worker()
    await worker.publish()
    users = await column(
        session,
        "SELECT user_id FROM tobevpn.tobevpn_notification_recipients WHERE notification_id=:id",
        id=item,
    )
    assert {names[user_id] for user_id in users} == expected
    await worker.send()
    assert set(google.tokens) == expected


async def test_public_and_guest_pushes(session, make_worker, google, add_user):
    await add_user(1, "one")
    await add_user(2, "two")
    await session.execute(text("UPDATE users SET is_blocked=true WHERE telegram_id=2"))
    await add_device(session, "guest")
    await add_device(session, "customer", 1)
    await add_device(session, "blocked", 2)
    await add_device(session, "desktop", platform="desktop")
    worker = make_worker()
    await schedule(session, guests_only=True)
    await worker.publish()
    await worker.send()
    assert google.tokens == ["guest"]
    google.sent.clear()
    await schedule(session)
    await worker.publish()
    await worker.send()
    assert google.tokens == ["customer", "guest"]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE tobevpn.device_sessions SET revoked_at=now()",
        "UPDATE tobevpn.device_sessions SET refresh_expires_at=now()-interval '1 second'",
        "UPDATE tobevpn.device_sessions SET session_id=gen_random_uuid()",
        "UPDATE tobevpn.device_sessions SET push_token=NULL",
        "UPDATE tobevpn.linked_devices SET telegram_id=2",
        "UPDATE tobevpn.linked_devices SET telegram_id=NULL",
        "UPDATE users SET is_blocked=true",
        "UPDATE tobevpn.tobevpn_notifications SET published_at=now()-interval '25 hours'",
    ],
)
async def test_what_changed_while_queued_is_dropped(session, make_worker, google, add_user, change):
    await add_user(1, "one")
    await add_user(2, "two")
    await add_device(session, "phone", 1)
    await schedule(session, telegram_linked_only=True)
    worker = make_worker()
    await worker.publish()
    assert await queue(session) == ["phone"]
    await session.execute(text(change))
    await worker.send()
    assert google.sent == [] and await queue(session) == []


async def test_other_session_never_gets_an_addressed_push(session, make_worker, add_user):
    await add_user(1, "one")
    await add_device(session, "phone", 1, verified=2)
    await schedule(session, telegram_linked_only=True)
    await make_worker().publish()
    assert await queue(session) == []


async def test_retries_grow_and_end(session, make_worker, google):
    await add_device(session, "phone")
    google.answers["phone"] = httpx.Response(503)
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    for attempt, wait in enumerate((60, 120, 240, 480), start=1):
        started = datetime_now()
        await worker.send()
        row = (await session.execute(text("SELECT * FROM tobevpn.tobevpn_push_deliveries"))).one()
        assert row.attempts == attempt == len(google.sent)
        delay = (row.available_at - started).total_seconds()
        assert wait <= delay <= wait + 20
        await worker.send()
        assert len(google.sent) == attempt, "sent before its time"
        await make_due(session)
    await worker.send()
    assert len(google.sent) == 5 and await queue(session) == []


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        (httpx.Response(429, headers={"Retry-After": "600"}), True),
        (httpx.Response(500), True),
        (httpx.Response(401), True),
        (httpx.ConnectError("down"), True),
        (httpx.ReadTimeout("silent"), True),
        (httpx.Response(400, json={"error": "secret-detail"}), False),
        (httpx.Response(403), False),
        (httpx.Response(302, headers={"Location": "https://elsewhere.example"}), False),
        (httpx.Response(404, json={"error": {"details": [{"errorCode": "NOT_FOUND"}]}}), False),
    ],
)
async def test_firebase_answers(session, make_worker, google, answer, is_kept):
    await add_device(session, "phone")
    await add_device(session, "neighbour")
    google.answers["phone"] = answer
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    lines = []
    sink = logger.add(lambda line: lines.append(str(line)))
    try:
        await worker.send()
    finally:
        logger.remove(sink)
    assert google.tokens == ["neighbour", "phone"]
    assert await queue(session) == (["phone"] if is_kept else [])
    log = "".join(lines)
    assert "accepted by Firebase 1" in log
    assert not any(secret in log for secret in ("secret-detail", "bearer-1", "neighbour"))
    assert await column(
        session, "SELECT push_token FROM tobevpn.device_sessions WHERE push_token IS NOT NULL"
    ) == ["neighbour", "phone"]


async def test_retry_after_is_respected(session, make_worker, google):
    await add_device(session, "phone")
    google.answers["phone"] = httpx.Response(429, headers={"Retry-After": "600"})
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    await worker.send()
    [until] = await column(session, "SELECT available_at FROM tobevpn.tobevpn_push_deliveries")
    assert 590 < (until - datetime_now()).total_seconds() < 616


def test_retry_after_header():
    soon = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert 290 < _retry_after(format_datetime(soon, usegmt=True)) <= 300
    for value in (None, "", "5", "-7", "soon"):
        assert _retry_after(value) == 60


async def test_uninstalled_app_loses_its_token(session, make_worker, google):
    await add_device(session, "phone")
    google.answers["phone"] = httpx.Response(
        404, json={"error": {"details": [{"errorCode": "UNREGISTERED"}]}}
    )
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    await worker.send()
    assert await queue(session) == []
    assert (
        await column(
            session, "SELECT device_id FROM tobevpn.device_sessions WHERE push_token IS NOT NULL"
        )
        == []
    )


async def test_failed_authorization_waits(session, make_worker, google):
    for number in range(3):
        await add_device(session, f"phone-{number}")
    google.oauth_status = 403
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    await worker.send()
    assert (len(google.oauth), google.sent) == (1, [])
    assert len(await queue(session)) == 3


async def test_expired_bearer_is_renewed(session, make_worker, google):
    await add_device(session, "phone")
    google.answers["phone"] = httpx.Response(401)
    worker = make_worker()
    await schedule(session)
    await worker.publish()
    await worker.send()
    google.answers.clear()
    await make_due(session)
    await worker.send()
    assert [bearer for bearer, _ in google.sent] == ["Bearer bearer-1", "Bearer bearer-2"]


async def test_prune(session, make_worker):
    old = await schedule(session, due="now()-interval '31 days'")
    kept = await schedule(session)
    await make_worker(handler="device").prune()
    assert len(await column(session, "SELECT id FROM tobevpn.tobevpn_notifications")) == 2
    assert await make_worker().prune() == 1
    assert old != kept
    assert await column(session, "SELECT id FROM tobevpn.tobevpn_notifications") == [kept]


@pytest.fixture
async def committed(engine):
    """Two connections see each other's work, so it is removed by hand."""
    sessions = [AsyncSession(engine, expire_on_commit=False) for _ in range(3)]
    try:
        yield sessions
    finally:
        for item in sessions:
            await item.rollback()
        await sessions[0].execute(
            text(
                "TRUNCATE tobevpn.tobevpn_notifications, tobevpn.device_sessions,"
                " tobevpn.linked_devices CASCADE"
            )
        )
        await sessions[0].commit()
        for item in sessions:
            await item.close()


async def test_two_senders_share_the_queue_without_duplicates(committed, make_worker, google):
    setup, first, second = committed
    for number in range(100):
        await add_device(setup, f"phone-{number:03}")
    for _ in range(3):
        await schedule(setup)
    await setup.commit()
    workers = [make_worker(session=item) for item in (first, second)]
    await asyncio.gather(*(worker.publish() for worker in workers))
    assert await column(setup, "SELECT count(*) FROM tobevpn.tobevpn_push_deliveries") == [300]
    await setup.commit()
    await asyncio.gather(*(worker.send() for worker in workers))
    sent = [(message["token"], message["data"]["notification_id"]) for _, message in google.sent]
    assert len(sent) == len(set(sent)) == 300
    assert {bearer for bearer, _ in google.sent} == {"Bearer bearer-1", "Bearer bearer-2"}
    assert await queue(setup) == []


async def test_lost_lease_is_left_to_the_next_sender(committed):
    setup, first, second = committed
    await add_device(setup, "phone")
    item = await schedule(setup)
    await setup.execute(
        text(
            "INSERT INTO tobevpn.tobevpn_push_deliveries"
            "(notification_id,device_id,device_session_id,available_at)"
            " SELECT :item,device_id,session_id,now() FROM tobevpn.device_sessions"
        ),
        {"item": item},
    )
    await setup.commit()
    now = datetime_now()
    stale, fresh = now + timedelta(minutes=2), now + timedelta(minutes=9)
    [claimed] = await DevicePushRepository(first).claim(now, stale, limit=16)
    await first.commit()
    assert await DevicePushRepository(second).claim(now, fresh, limit=16) == []
    late = now + timedelta(minutes=3)
    assert await DevicePushRepository(second).claim(late, fresh, limit=16) == [claimed]
    await second.commit()
    await DevicePushRepository(first).finish([claimed], stale)
    await DevicePushRepository(first).postpone(claimed, now, stale)
    await first.commit()
    [until] = await column(setup, "SELECT available_at FROM tobevpn.tobevpn_push_deliveries")
    assert until == fresh


async def test_same_token_registered_twice_at_once(committed):
    setup, first, second = committed
    for name in ("one", "two"):
        await add_device(setup, name)
    ids = dict(
        (await setup.execute(text("SELECT device_id, session_id FROM tobevpn.device_sessions")))
        .tuples()
        .all()
    )
    await setup.commit()

    async def register(item, name):
        return await DevicePushRepository(item).register_token(name, ids[name], "shared")

    assert await register(first, "one")
    waiting = asyncio.create_task(register(second, "two"))
    await asyncio.sleep(0.3)
    assert not waiting.done()
    await first.commit()
    with pytest.raises(PushTokenConflictError) as caught:
        await waiting
    assert isinstance(caught.value.__cause__, DBAPIError)

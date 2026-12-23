from datetime import timedelta

import pytest
from sqlalchemy import text

from app.core.constants import API_V1
from app.core.enums import BroadcastDelivery, BroadcastStatus, Locale
from app.core.utils.time import datetime_now
from app.modules.broadcasts.dto import (
    BroadcastAppAudience,
    BroadcastAudienceDto,
    BroadcastContentDto,
)
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.usecases import StartBroadcastUseCase
from app.modules.tobevpn.dto import NotificationReaderDto
from app.modules.tobevpn.notification_repository import DeviceNotificationRepository
from tests.modules.broadcasts.factories import set_broadcast
from tests.modules.broadcasts.test_admin_router import admin_headers
from tests.modules.broadcasts.test_repository import save_dto
from tests.modules.tobevpn.test_pushes import add_device, queue

__all__ = ["admin_headers"]

URL = f"{API_V1}/broadcasts"


def body(audience=None, **overrides):
    return {
        "title": "Новая версия",
        "category": "SERVICE",
        "audience": audience or {},
        "default_locale": "ru",
        "contents": {"ru": {"text": " Обновите <приложение> \n"}},
        "delivery": "APP",
        **overrides,
    }


@pytest.fixture
def api(client, admin_headers):
    async def call(method, path="", json=None, status=200):
        response = await client.request(method, f"{URL}{path}", json=json, headers=admin_headers)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    return call


@pytest.fixture
def start(test_container):
    async def run(broadcast_id):
        async with test_container() as request:
            await (await request.get(StartBroadcastUseCase)).system(broadcast_id)

    return run


@pytest.fixture
def publish(api, start):
    async def run(**overrides):
        item = (await api("POST", json=body(**overrides), status=201))["id"]
        await api("POST", f"/{item}/actions/send", json={})
        await start(item)
        return await api("GET", f"/{item}")

    return run


@pytest.fixture
def feed(session):
    async def read(user=None, *, guest=False):
        reader = NotificationReaderDto(
            key=f"u:{user.id}" if user else "s:1", user_id=user and user.id, is_guest=guest
        )
        repository = DeviceNotificationRepository(session)
        items = await repository.list_visible(reader, preview_length=100, limit=10)
        for item in items:
            await repository.mark_read(item.id, reader, datetime_now())
        return [(item.title, item.preview) for item in items]

    return read


ITEM = ("Новая версия", "Обновите <приложение>")


async def test_customers_with_the_app_get_the_announcement(
    session, api, publish, start, feed, add_user
):
    phone, laptop, without = [
        await add_user(number, name)
        for number, name in ((201, "phone"), (202, "laptop"), (203, "bot"))
    ]
    await add_user(204, "tv")
    await add_device(session, "phone", 201)
    await add_device(session, "laptop", 202, platform="desktop")
    await add_device(session, "tv", 204, platform="tv")
    await add_device(session, "guest")

    item = await publish(buttons=[{"kind": "APP_PLANS"}])
    assert (item["status"], item["total_count"], item["sent_count"]) == ("COMPLETED", 2, 2)
    assert (item["app_read_count"], item["recallable_count"]) == (0, 2)
    assert await queue(session) == ["phone"]
    assert await feed(phone) == await feed(laptop) == [ITEM]
    assert await feed(without) == await feed(guest=True) == []
    action = await session.scalar(text("SELECT action FROM tobevpn.tobevpn_notifications"))
    assert action == "plans"

    recipients = await api("GET", f"/{item['id']}/recipients")
    assert {(r["user_id"], r["channel"], r["status"]) for r in recipients["items"]} == {
        (phone.id, "APP", "SENT"),
        (laptop.id, "APP", "SENT"),
    }
    [listed] = (await api("GET"))["items"]
    assert (listed["delivery"], listed["title"], listed["sent_count"]) == ("APP", ITEM[0], 2)

    # a redelivered task publishes nothing more
    await start(item["id"])
    assert (await api("GET", f"/{item['id']}"))["app_read_count"] == 2


async def test_filters_narrow_the_customers(session, api, publish, feed, add_user):
    chosen, other = await add_user(201, "chosen"), await add_user(202, "other")
    await add_device(session, "a", 201)
    await add_device(session, "b", 202)
    audience = {"user_ids": [chosen.id]}
    preview = await api(
        "POST",
        "/actions/preview-audience",
        json={"audience": audience, "category": "SERVICE", "delivery": "APP"},
    )
    assert (preview["total"], preview["by_channel"]) == (1, {"APP": 1})
    assert (await publish(audience=audience))["sent_count"] == 1
    assert await queue(session) == ["a"]
    assert await feed(chosen) == [ITEM]
    assert await feed(other) == []


@pytest.mark.parametrize(
    ("scope", "installations", "pushes"),
    [("EVERYONE", 3, ["guest", "phone"]), ("GUESTS", 1, ["guest"])],
)
async def test_installations_without_an_account(
    session, api, publish, feed, add_user, scope, installations, pushes
):
    user = await add_user(201, "phone")
    blocked = await add_user(202, "blocked")
    await session.execute(text("UPDATE users SET is_blocked=true WHERE id=:id"), {"id": blocked.id})
    await add_device(session, "phone", 201)
    await add_device(session, "laptop", 201, platform="desktop")
    await add_device(session, "banned", 202)
    await add_device(session, "guest")
    await add_device(session, "tv", platform="tv")
    await add_device(session, "gone")
    await session.execute(
        text("UPDATE tobevpn.device_sessions SET revoked_at=now() WHERE device_id='gone'")
    )
    audience = {"app_audience": scope}
    preview = await api(
        "POST",
        "/actions/preview-audience",
        json={"audience": audience, "category": "SERVICE", "delivery": "APP"},
    )
    assert preview == {
        "total": installations,
        "by_locale": {},
        "by_channel": {"APP": installations},
    }
    item = await publish(audience=audience)
    assert (item["total_count"], item["sent_count"]) == (installations, installations)
    assert [name for name in await queue(session) if name != "tv"] == pushes
    assert await feed(guest=True) == [ITEM]
    assert await feed(user) == ([ITEM] if scope == "EVERYONE" else [])


async def test_recall_takes_it_out_of_the_app(session, api, publish, feed, add_user):
    user = await add_user(201, "phone")
    await add_device(session, "phone", 201)
    item = await publish()
    # Telegram's 48 hours don't apply to the feed
    await set_broadcast(session, item["id"], started_at=datetime_now() - timedelta(days=5))
    recalled = await api("POST", f"/{item['id']}/actions/recall", json={})
    assert (recalled["sent_count"], recalled["recalled_count"]) == (0, 1)
    assert recalled["recallable_count"] == 0
    assert await feed(user) == await queue(session) == []
    [recipient] = (await api("GET", f"/{item['id']}/recipients"))["items"]
    assert recipient["status"] == "RECALLED"
    assert (await api("GET", f"/{item['id']}"))["app_read_count"] is None
    for action in ("recall", "retry", "cancel"):
        await api("POST", f"/{item['id']}/actions/{action}", json={}, status=409)
    assert (await api("GET", f"/{item['id']}"))["recalled_count"] == 1


async def test_a_deleted_broadcast_stays_in_the_app(session, api, publish, feed, add_user):
    user = await add_user(201, "phone")
    await add_device(session, "phone", 201)
    item = await publish()
    await api("DELETE", f"/{item['id']}", status=204)
    assert await feed(user) == [ITEM]


async def test_it_does_not_wait_for_a_telegram_broadcast(session, start):
    repository = BroadcastRepository(session)
    now = datetime_now()
    due = {"status": BroadcastStatus.SCHEDULED, "scheduled_at": now - timedelta(minutes=1)}
    sending, waiting, app = [
        (await repository.create(dto, created_by=None)).id
        for dto in (
            save_dto(),
            save_dto(),
            save_dto(
                title="News",
                contents={Locale.EN: BroadcastContentDto(text="Text")},
                delivery=BroadcastDelivery.APP,
                audience=BroadcastAudienceDto(app_audience=BroadcastAppAudience.EVERYONE),
            ),
        )
    ]
    await set_broadcast(session, sending, status=BroadcastStatus.SENDING)
    await set_broadcast(session, waiting, **due)
    await set_broadcast(session, app, **due)
    assert await repository.next_due(now) == waiting
    assert await repository.next_due(now, app_only=True) == app
    await start(waiting)
    await start(app)
    assert (await repository.get_by_id(waiting)).status is BroadcastStatus.SCHEDULED
    assert (await repository.get_by_id(app)).status is BroadcastStatus.COMPLETED


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"title": None}, "BROADCAST_APP_TITLE_INVALID"),
        ({"title": "a" * 101}, "BROADCAST_APP_TITLE_INVALID"),
        ({"contents": {"ru": {"text": " "}}}, "BROADCAST_APP_TEXT_INVALID"),
        ({"contents": {"ru": {"text": "a" * 3001}}}, "BROADCAST_APP_TEXT_INVALID"),
        ({"contents": {"en": {"text": "a"}}}, "BROADCAST_DEFAULT_LOCALE_MISSING"),
        (
            {"contents": {"ru": {"text": "a"}, "en": {"text": "a"}}},
            "BROADCAST_DEFAULT_LOCALE_MISSING",
        ),
        ({"contents": {"ru": {"text": "{ $name }"}}}, "BROADCAST_VARIABLE_UNKNOWN"),
        ({"buttons": [{"kind": "BUY"}]}, "BROADCAST_BUTTONS_INVALID"),
        (
            {"buttons": [{"kind": "APP_PLANS"}, {"kind": "APP_CHANNEL"}]},
            "BROADCAST_BUTTONS_INVALID",
        ),
        ({"promocode_id": 1}, "BROADCAST_DELIVERY_INVALID"),
        ({"post_to_channel": True}, "BROADCAST_DELIVERY_INVALID"),
        ({"email_fallback": True}, "BROADCAST_DELIVERY_INVALID"),
        (
            {"audience": {"app_audience": "EVERYONE", "user_ids": [1]}},
            "BROADCAST_AUDIENCE_INVALID",
        ),
        (
            {"delivery": "TELEGRAM", "audience": {"app_audience": "EVERYONE"}},
            "BROADCAST_DELIVERY_INVALID",
        ),
        (
            {
                "delivery": "TELEGRAM",
                "contents": {"ru": {"text": "a", "button_labels": ["a"]}},
                "buttons": [{"kind": "APP_PLANS"}],
            },
            "BROADCAST_BUTTONS_INVALID",
        ),
    ],
)
async def test_what_the_app_cannot_show_is_refused(api, overrides, code):
    assert (await api("POST", json=body(**overrides), status=400))["code"] == code

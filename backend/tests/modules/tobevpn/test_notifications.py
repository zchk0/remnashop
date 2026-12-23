from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from app.modules.tobevpn.api.schemas import RegisterPushTokenRequest
from app.modules.tobevpn.push_repository import DevicePushRepository
from tests.modules.tobevpn.conftest import HEADERS, TOKEN, add_session

FEED = "/api/device/notifications"
PUSH = "/api/device/push-registration"


@pytest.fixture
def notify(session):
    async def add(title, *, users=(), **columns):
        item = uuid4()
        fields = {
            "id": item,
            "title": title,
            "body": f"{title} body",
            "is_public": False,
            "guests_only": False,
            **columns,
        }
        dates = {"published_at": "now()", "expires_at": "now()+interval '1 day'"}
        dates |= {name: fields.pop(name) for name in dates if name in fields}
        names = [*fields, *dates]
        values = [*(f":{name}" for name in fields), *dates.values()]
        await session.execute(
            text(
                f"INSERT INTO tobevpn.tobevpn_notifications ({','.join(names)})"
                f" VALUES ({','.join(values)})"
            ),
            fields,
        )
        for user_id in users:
            await session.execute(
                text("INSERT INTO tobevpn.tobevpn_notification_recipients VALUES (:item, :user)"),
                {"item": item, "user": user_id},
            )
        return item

    return add


async def titles(client, headers=HEADERS):
    answer = await client.get(FEED, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "private, no-store"
    assert answer.json()["success"] is True
    return {item["title"] for item in answer.json()["data"]}


async def relink(session, telegram_id):
    await session.execute(
        text("UPDATE tobevpn.linked_devices SET telegram_id=:id WHERE device_id='test-device'"),
        {"id": telegram_id},
    )


async def test_audiences_follow_the_account(client, session, device, owner, add_user, notify):
    other = await add_user(456, "other")
    await notify("public", is_public=True)
    await notify("guests", guests_only=True)
    await notify("mine", users=[owner.id])
    await notify("theirs", users=[other.id])
    await notify("both", users=[owner.id, other.id])
    assert await titles(client) == {"public", "mine", "both"}
    # the verified id stays the old one: the feed goes by the binding
    await relink(session, 456)
    assert await titles(client) == {"public", "theirs", "both"}
    # bound, but not a customer any more: neither addressed nor a guest
    await relink(session, 789)
    assert await titles(client) == {"public"}
    await relink(session, None)
    assert await titles(client) == {"public", "guests"}
    await session.execute(text("DELETE FROM tobevpn.linked_devices"))
    assert await titles(client) == {"public", "guests"}


async def test_deleted_customer_reads_nothing_addressed(client, session, device, owner, notify):
    await notify("mine", users=[owner.id])
    await session.execute(text("UPDATE users SET deleted_at=now() WHERE id=:id"), {"id": owner.id})
    assert await titles(client) == set()


async def test_only_published_and_current(client, device, owner, notify):
    past = "now()-interval '1 second'"
    hidden = [
        await notify("later", is_public=True, published_at="now()+interval '1 hour'"),
        await notify("expired", is_public=True, expires_at=past),
        await notify("scheduled", is_public=True, scheduled_delivery='{"queue_push": true}'),
    ]
    assert await titles(client) == set()
    for item in hidden:
        assert (await client.get(f"{FEED}/{item}", headers=HEADERS)).status_code == 404
        assert (await client.post(f"{FEED}/{item}/read", headers=HEADERS)).status_code == 404


async def test_feed_order_limit_and_preview(client, device, notify):
    for number in range(52):
        await notify(
            f"n{number}",
            is_public=True,
            body="ж" * 200,
            published_at=f"now()-interval '{number} minutes'",
        )
    data = (await client.get(FEED, headers=HEADERS)).json()["data"]
    assert [item["title"] for item in data] == [f"n{number}" for number in range(50)]
    assert set(data[0]) == {"id", "title", "preview", "published_at", "read_at"}
    assert data[0]["preview"] == "ж" * 180
    assert data[0]["read_at"] is None


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        (None, {"action": None}),
        ("plans", {"action": "plans"}),
        ("year_summary", {"action": "year_summary"}),
        (
            "channel",
            {
                "action": "url",
                "action_url": "https://t.me/meow_meow_vpn",
                "action_label": "Перейти в канал",
            },
        ),
    ],
)
async def test_details(client, device, notify, action, expected):
    item = await notify("news", is_public=True, action=action)
    answer = await client.get(f"{FEED}/{item}", headers=HEADERS)
    assert answer.headers["cache-control"] == "private, no-store"
    data = answer.json()["data"]
    assert data.pop("published_at").endswith("Z")
    assert data == {
        "id": str(item),
        "title": "news",
        "preview": "news body",
        "body": "news body",
        "read_at": None,
        **expected,
    }


async def test_somebody_elses_notification(client, device, owner, add_user, notify):
    other = await add_user(456, "other")
    for item in (await notify("theirs", users=[other.id]), await notify("g", guests_only=True)):
        for answer in (
            await client.get(f"{FEED}/{item}", headers=HEADERS),
            await client.post(f"{FEED}/{item}/read", headers=HEADERS),
        ):
            assert answer.status_code == 404
            assert answer.json() == {"code": "NOT_FOUND", "detail": "Notification not found"}
    assert (await client.get(f"{FEED}/1", headers=HEADERS)).status_code == 422


async def test_read_mark_belongs_to_the_account(client, session, device, owner, add_user, notify):
    await add_user(456, "other")
    item = await notify("news", is_public=True)
    first = (await client.post(f"{FEED}/{item}/read", headers=HEADERS)).json()
    again = (await client.post(f"{FEED}/{item}/read", headers=HEADERS)).json()
    assert first == again == {"success": True, "data": {"read_at": first["data"]["read_at"]}}

    async def mark(headers=HEADERS):
        [row] = (await client.get(FEED, headers=headers)).json()["data"]
        detail = (await client.get(f"{FEED}/{item}", headers=headers)).json()["data"]
        assert detail["read_at"] == row["read_at"]
        return row["read_at"]

    assert await mark() == first["data"]["read_at"]
    # the customer's second device
    await add_session(session, "second", "second-token")
    await session.execute(
        text(
            "INSERT INTO tobevpn.linked_devices(device_id,telegram_id,anon_traffic_bytes)"
            " VALUES ('second',123,0)"
        )
    )
    second = {"Authorization": "Bearer second-token"}
    assert await mark(second) == first["data"]["read_at"]
    await relink(session, 456)
    assert await mark() is None
    await relink(session, None)
    assert await mark() is None
    guest = (await client.post(f"{FEED}/{item}/read", headers=HEADERS)).json()["data"]["read_at"]
    assert await mark() == guest
    await relink(session, 123)
    assert await mark() == first["data"]["read_at"]


async def test_blocked_customer(client, session, device, owner, notify):
    item = await notify("news", is_public=True)
    await session.execute(text("UPDATE users SET is_blocked=true WHERE id=:id"), {"id": owner.id})
    for answer in (
        await client.get(FEED, headers=HEADERS),
        await client.get(f"{FEED}/{item}", headers=HEADERS),
        await client.post(f"{FEED}/{item}/read", headers=HEADERS),
    ):
        assert answer.status_code == 403
        assert answer.json() == {"code": "USER_BLOCKED", "detail": "User is blocked"}


async def test_feed_needs_a_session(client):
    for method, path in (("GET", FEED), ("GET", f"{FEED}/{uuid4()}"), ("PUT", PUSH)):
        body = {"token": "t"} if method == "PUT" else None
        assert (await client.request(method, path, json=body)).status_code == 401


async def push_tokens(session):
    rows = await session.execute(
        text("SELECT device_id, push_token FROM tobevpn.device_sessions ORDER BY device_id")
    )
    return dict(rows.tuples().all())


@pytest.fixture
async def android(session, device):
    await add_session(session, "neighbour", "neighbour-token")
    await session.execute(text("UPDATE tobevpn.device_sessions SET platform='android'"))


async def register(client, token, headers=HEADERS):
    return await client.put(PUSH, headers=headers, json={"token": token})


async def test_push_token_moves_between_devices(client, session, android):
    answer = await register(client, "fcm:token-1")
    assert (answer.status_code, answer.content) == (204, b"")
    assert await push_tokens(session) == {"neighbour": None, "test-device": "fcm:token-1"}
    assert (await register(client, "fcm:token-1")).status_code == 204
    neighbour = {"Authorization": "Bearer neighbour-token"}
    assert (await register(client, "fcm:token-1", neighbour)).status_code == 204
    assert await push_tokens(session) == {"neighbour": "fcm:token-1", "test-device": None}
    assert (await register(client, "fcm:token-2")).status_code == 204
    assert await push_tokens(session) == {
        "neighbour": "fcm:token-1",
        "test-device": "fcm:token-2",
    }


@pytest.mark.parametrize("token", ["a b", "a\tb", "a\n", "жетон", "a\x00", "", "a" * 513, None])
async def test_push_token_is_checked(client, session, android, token):
    answer = await register(client, token)
    assert answer.status_code == 422
    assert answer.json()["code"] == "REQUEST_INVALID"
    if token and len(token) < 513:
        assert answer.json()["detail"] == "Invalid Firebase registration"
    assert not any((await push_tokens(session)).values())


async def test_push_is_for_android(client, session, device):
    answer = await register(client, "fcm:token-1")
    assert (answer.status_code, answer.json()) == (
        403,
        {"code": "PERMISSION_DENIED", "detail": "Android device session required"},
    )


async def test_replaced_session_leaves_the_token_alone(client, session, android, monkeypatch):
    neighbour = {"Authorization": "Bearer neighbour-token"}
    assert (await register(client, "fcm:token-1", neighbour)).status_code == 204
    original = DevicePushRepository.register_token

    async def replaced(self, device_id, session_id, token):
        return await original(self, device_id, UUID(int=1), token)

    monkeypatch.setattr(DevicePushRepository, "register_token", replaced)
    answer = await register(client, "fcm:token-1")
    assert (answer.status_code, answer.json()["detail"]) == (401, "Device session changed")
    assert await push_tokens(session) == {"neighbour": "fcm:token-1", "test-device": None}


def test_the_token_stays_out_of_repr():
    assert TOKEN not in repr(RegisterPushTokenRequest(token=TOKEN))

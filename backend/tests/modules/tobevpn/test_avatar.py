import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text

from app.core.telegram_api import BotApiError
from app.modules.settings.dto import UpdateBotSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.tobevpn.avatar_cache import DeviceAvatarCache
from tests.fakes.telegram_bot import FakeBotSession, flood, refusal, use_fake_bot
from tests.modules.tobevpn.conftest import HEADERS, add_session

AVATAR = "/api/user/avatar"
PHOTO = b"\xff\xd8\xff\x00photo"
PHOTOS = {"photos": [[{"file_id": "small"}, {"file_id": "large"}]]}
REFUSED = {"code": "BAD_GATEWAY", "detail": "Failed to fetch Telegram profile photo"}


@pytest.fixture
async def bot(session, monkeypatch) -> FakeBotSession:
    await SettingsRepository(session).update_bot_settings(UpdateBotSettingsDto(token="1:secret"))
    replies = {
        "getUserProfilePhotos": PHOTOS,
        "getFile": lambda params: {"file_path": params["file_id"]},
    }
    return use_fake_bot(monkeypatch, FakeBotSession(replies, {"large": PHOTO}))


async def test_photo_is_cached(client, device, bot):
    for _ in range(2):
        response = await client.get(AVATAR, headers=HEADERS)
        assert (response.status_code, response.content) == (200, PHOTO)
        assert response.headers["content-type"] == "image/jpeg"
        assert response.headers["cache-control"] == "private, max-age=300"
    assert bot.called("getUserProfilePhotos") == [{"user_id": 123, "limit": 1}]


async def test_photo_belongs_to_the_linked_account(client, device, bot, session):
    assert (await client.get(AVATAR, headers=HEADERS)).status_code == 200
    await session.execute(text("UPDATE tobevpn.linked_devices SET telegram_id=124"))
    await client.get(AVATAR, headers=HEADERS, params={"telegram_id": 123})
    assert [call["user_id"] for call in bot.called("getUserProfilePhotos")] == [123, 124]


async def test_no_photo(client, device, bot):
    bot.replies["getUserProfilePhotos"] = {"photos": []}
    response = await client.get(AVATAR, headers=HEADERS)
    assert response.status_code == 404
    assert response.json() == {"code": "NOT_FOUND", "detail": "Telegram profile photo not found"}


@pytest.mark.parametrize(
    ("method", "reply"),
    [
        ("getUserProfilePhotos", refusal(400, "Bad Request: user not found")),
        ("getUserProfilePhotos", flood(30)),
        ("getUserProfilePhotos", BotApiError("getUserProfilePhotos: TimeoutError")),
        ("getFile", {"file_id": "large"}),
    ],
)
async def test_telegram_failure_is_not_cached(client, device, bot, method, reply):
    working = bot.replies[method]
    bot.replies[method] = reply
    response = await client.get(AVATAR, headers=HEADERS)
    assert (response.status_code, response.json()) == (502, REFUSED)
    bot.replies[method] = working
    assert (await client.get(AVATAR, headers=HEADERS)).status_code == 200


async def test_bot_not_configured(client, device):
    response = await client.get(AVATAR, headers=HEADERS)
    assert (response.status_code, response.json()) == (502, REFUSED)


async def test_quota_is_per_device(client, device, bot, session):
    for _ in range(20):
        assert (await client.get(AVATAR, headers=HEADERS)).status_code == 200
    refused = await client.get(AVATAR, headers=HEADERS)
    assert refused.status_code == 429
    assert refused.json() == {
        "code": "RATE_LIMITED",
        "detail": "Avatar request rate limit exceeded",
    }
    assert 0 < int(refused.headers["retry-after"]) <= 60
    await add_session(session, "second-device", "second-token")
    await session.execute(
        text("""
            INSERT INTO tobevpn.linked_devices(device_id,telegram_id,anon_traffic_bytes)
            VALUES ('second-device',123,0)
        """)
    )
    other = await client.get(AVATAR, headers={"Authorization": "Bearer second-token"})
    assert other.status_code == 200


async def test_guest_has_no_photo(client, device, bot, session):
    await session.execute(text("DELETE FROM tobevpn.linked_devices"))
    assert (await client.get(AVATAR, headers=HEADERS)).status_code == 403
    assert (await client.get(AVATAR)).status_code == 401
    assert not bot.calls


async def test_cache_failure_only_costs_a_request(monkeypatch, redis):
    async def fail(*args, **kwargs):
        raise RedisConnectionError("down")

    monkeypatch.setattr(redis, "get", fail)
    monkeypatch.setattr(redis, "set", fail)
    cache = DeviceAvatarCache(redis)
    await cache.put(1, PHOTO)
    assert await cache.get(1) is None

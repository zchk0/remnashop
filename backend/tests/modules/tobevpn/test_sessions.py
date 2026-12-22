import pytest
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.constants import REDIS_KEY_PREFIX
from app.modules.tobevpn.api import dependencies
from app.modules.tobevpn.api.errors import DeviceError
from app.modules.tobevpn.repository import DeviceSessionRepository
from tests.modules.tobevpn.conftest import HEADERS, PATH, TOKEN, add_session

LIMITED = {"code": "RATE_LIMITED", "detail": "Rate limit exceeded"}


async def test_linked_and_guest_device(client, device, session):
    repo = DeviceSessionRepository(session)
    active = await repo.find_active(TOKEN)
    assert active and active.platform == "desktop"
    assert (active.device_id, active.panel_user_id, active.panel_user_uuid, active.short_uuid) == (
        "test-device",
        456,
        "panel",
        "short",
    )
    await session.execute(text("DELETE FROM tobevpn.linked_devices WHERE device_id='test-device'"))
    guest = await repo.find_active(TOKEN)
    assert guest and guest.telegram_id is None and guest.verified_telegram_id == 123
    denied = await client.get(PATH, headers=HEADERS)
    assert denied.status_code == 403
    assert denied.json() == {
        "code": "PERMISSION_DENIED",
        "detail": "Current device session is not linked to a Telegram user",
    }


@pytest.mark.parametrize("auth", ["", "Basic example", "Bearer invalid"])
async def test_invalid_token(client, auth):
    response = await client.get(PATH, headers={"Authorization": auth})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.parametrize(
    "change", ["revoked_at=now()", "access_expires_at=now()", "access_token_hash='rotated'"]
)
async def test_stale_session(client, device, session, change):
    await session.execute(
        text(f"UPDATE tobevpn.device_sessions SET {change} WHERE device_id='test-device'")
    )
    assert (await client.get(PATH, headers=HEADERS)).status_code == 401


def test_object_detail_names_the_code():
    error = DeviceError(404, {"code": "USER_NOT_FOUND", "message": "User not found"})
    assert error.code == "USER_NOT_FOUND"
    assert DeviceError(404, "User not found").code == "NOT_FOUND"
    assert DeviceError(403, "User is blocked", code="USER_BLOCKED").code == "USER_BLOCKED"


async def test_devices_behind_one_address_have_their_own_quota(
    client, device, session, monkeypatch
):
    monkeypatch.setattr(dependencies, "_RATE_LIMIT", 2)
    await add_session(session, "neighbour", "neighbour-token")
    neighbour = {"Authorization": "Bearer neighbour-token"}
    for _ in range(2):
        assert (await client.get(PATH, headers=HEADERS)).status_code == 404
    limited = await client.get(PATH, headers=HEADERS)
    assert (limited.status_code, limited.json()) == (429, LIMITED)
    assert 0 < int(limited.headers["retry-after"]) <= 60
    assert (await client.get(PATH, headers=neighbour)).status_code == 403

    # neither a new address nor a new token gives the device another budget
    moved = {**HEADERS, "X-Forwarded-For": "203.0.113.8"}
    assert (await client.get(PATH, headers=moved)).status_code == 429
    await session.execute(text("DELETE FROM tobevpn.device_sessions WHERE device_id='test-device'"))
    await add_session(session, "test-device", "renewed-token")
    renewed = {"Authorization": "Bearer renewed-token"}
    assert (await client.get(PATH, headers=renewed)).status_code == 429


async def test_invalid_tokens_share_the_address_quota(client, device, monkeypatch):
    monkeypatch.setattr(dependencies, "_RATE_LIMIT", 2)
    for token in ("one", "two"):
        bad = {"Authorization": f"Bearer {token}"}
        assert (await client.get(PATH, headers=bad)).status_code == 401
    assert (await client.get(PATH)).status_code == 429
    assert (await client.get(PATH, headers={"X-Forwarded-For": "203.0.113.8"})).status_code == 401
    assert (await client.get(PATH, headers=HEADERS)).status_code == 404


async def test_address_guard_is_apart_from_the_dashboard(client, device, redis: Redis):
    prefix = f"{REDIS_KEY_PREFIX}ratelimit"
    await redis.set(f"{prefix}:global:ip:127.0.0.1", 300, ex=60)
    assert (await client.get(PATH, headers=HEADERS)).status_code == 404
    await redis.set(f"{prefix}:device-guard:ip:127.0.0.1", 3000, ex=40)
    limited = await client.get(PATH, headers=HEADERS)
    assert (limited.status_code, limited.json()) == (429, LIMITED)
    assert 0 < int(limited.headers["retry-after"]) <= 40


async def test_lookup_leaves_the_session_untouched(device, session):
    # rotation and last_used_at still belong to the old service
    query = text("SELECT * FROM tobevpn.device_sessions WHERE device_id='test-device'")
    before = (await session.execute(query)).mappings().one()
    assert await DeviceSessionRepository(session).find_active(TOKEN)
    assert (await session.execute(query)).mappings().one() == before

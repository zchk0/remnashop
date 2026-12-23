import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import RotateDeviceSessionDto
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.tobevpn.session_tokens import REFRESH_LIFETIME, token_digest
from tests.modules.tobevpn.conftest import HEADERS, add_session

BOOTSTRAP, REFRESH, LOGOUT = (f"/api/device/{name}" for name in ("bootstrap", "refresh", "logout"))
TRAFFIC = "/api/device/traffic"
STALE = {"code": "AUTH_REQUIRED", "detail": "Invalid or expired refresh token"}


@pytest.fixture
def row(session):
    async def find(table, device_id="test-device"):
        result = await session.execute(
            text(f"SELECT * FROM tobevpn.{table} WHERE device_id=:id"), {"id": device_id}
        )
        return result.mappings().one()

    return find


async def bootstrap(client, **body):
    response = await client.post(BOOTSTRAP, json=body)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def refresh(client, token):
    return await client.post(REFRESH, json={"refresh_token": token})


async def works(client, access):
    answer = await client.get(TRAFFIC, headers={"Authorization": f"Bearer {access}"})
    return answer.status_code == 200


async def test_new_installation(client, row):
    data = await bootstrap(client, device_id="new", platform="ios", integrity_token="proof")
    access, refreshed = data.pop("access_token"), data.pop("refresh_token")
    assert data == {
        "token_type": "Bearer",
        "expires_in": 1800,
        "refresh_expires_in": 7776000,
        "device_id": "new",
        "telegram_id": None,
        "panel_user_uuid": None,
        "panel_user_id": None,
        "short_uuid": None,
        "is_linked": False,
    }
    assert await works(client, access)
    stored = await row("device_sessions", "new")
    assert stored["access_token_hash"] == token_digest(access)
    assert stored["refresh_token_hash"] == token_digest(refreshed)
    assert stored["integrity_token_hash"] == token_digest("proof")
    assert (await row("linked_devices", "new"))["platform"] == "ios"


async def test_bootstrap_replaces_the_session(client, device, session, row):
    await session.execute(
        text("UPDATE tobevpn.device_sessions SET push_token='push', integrity_token_hash='kept'")
    )
    before = await row("device_sessions")
    data = await bootstrap(client, device_id="test-device")
    assert data["is_linked"] and data["telegram_id"] == 123
    assert (data["panel_user_id"], data["short_uuid"]) == (456, "short")
    after = await row("device_sessions")
    assert after["session_id"] != before["session_id"]
    assert after["verified_telegram_id"] is None and after["push_token"] is None
    assert (after["platform"], after["integrity_token_hash"]) == ("desktop", "kept")
    assert (await row("linked_devices"))["platform"] == "android"
    assert (await client.get(TRAFFIC, headers=HEADERS)).status_code == 401


@pytest.mark.parametrize(
    "body",
    [{}, {"device_id": "x" * 129}, {"device_id": "a\0b"}, {"device_id": "x", "platform": "p" * 65}],
)
async def test_unusable_installation(client, body):
    response = await client.post(BOOTSTRAP, json=body)
    assert (response.status_code, response.json()["code"]) == (422, "REQUEST_INVALID")


async def test_refresh_works_once(client, device, session, row):
    first = await bootstrap(client, device_id="test-device")
    await session.execute(
        text("UPDATE tobevpn.device_sessions SET push_token='push', verified_telegram_id=123")
    )
    before = await row("device_sessions")
    second = (await refresh(client, first["refresh_token"])).json()["data"]
    assert second["telegram_id"] == 123 and second["refresh_token"] != first["refresh_token"]
    assert await works(client, second["access_token"])
    assert not await works(client, first["access_token"])
    after = await row("device_sessions")
    for kept in ("session_id", "verified_telegram_id", "push_token", "platform"):
        assert after[kept] == before[kept]

    again = await refresh(client, first["refresh_token"])
    assert (again.status_code, again.json()) == (401, STALE)
    assert await works(client, second["access_token"])


@pytest.mark.parametrize("change", ["revoked_at=now()", "refresh_expires_at=now()"])
async def test_refresh_of_an_ended_session(client, session, change):
    issued = await bootstrap(client, device_id="new")
    await session.execute(text(f"UPDATE tobevpn.device_sessions SET {change}"))
    assert (await refresh(client, issued["refresh_token"])).status_code == 401


async def test_refresh_without_the_device_row(client, session):
    issued = await bootstrap(client, device_id="new")
    await session.execute(text("DELETE FROM tobevpn.linked_devices"))
    data = (await refresh(client, issued["refresh_token"])).json()["data"]
    assert data["device_id"] is None and data["is_linked"] is False


async def test_two_refreshes_at_once(engine):
    """Separate connections: the loser waits for the winner's row and finds the token spent."""
    device_id, now = f"race-{uuid4()}", datetime_now()

    async def rotate(session, name):
        return await DeviceSessionRepository(session).rotate(
            RotateDeviceSessionDto(
                used_hash=device_id,
                access_hash=token_digest(device_id + name),
                refresh_hash=token_digest(name + device_id),
                access_expires_at=now + REFRESH_LIFETIME,
                refresh_expires_at=now + REFRESH_LIFETIME,
                now=now,
            )
        )

    async with AsyncSession(engine) as first, AsyncSession(engine) as second:
        await add_session(first, device_id, device_id)
        await first.commit()
        try:
            assert await rotate(first, "a") == device_id
            loser = asyncio.create_task(rotate(second, "b"))
            await asyncio.sleep(0.2)
            assert not loser.done()
            await first.commit()
            assert await loser is None
        finally:
            await second.rollback()
            await first.execute(
                text("DELETE FROM tobevpn.device_sessions WHERE device_id=:id"), {"id": device_id}
            )
            await first.commit()


async def test_logout(client, device, session, row):
    await session.execute(text("UPDATE tobevpn.device_sessions SET push_token='push'"))
    response = await client.post(LOGOUT, headers=HEADERS)
    assert (response.status_code, response.json()) == (200, {"success": True, "data": None})
    ended = await row("device_sessions")
    assert ended["revoked_at"] and ended["push_token"] is None
    assert ended["verified_telegram_id"] is None
    assert (await row("linked_devices"))["telegram_id"] == 123
    assert (await client.post(LOGOUT, headers=HEADERS)).status_code == 401


async def test_logout_leaves_a_newer_session(session, device, row):
    repo = DeviceSessionRepository(session)
    await repo.revoke("test-device", datetime_now(), session_id=uuid4())
    assert (await row("device_sessions"))["revoked_at"] is None

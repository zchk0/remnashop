from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.modules.settings import telegram_status
from app.modules.settings.dto import UpdateBotSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.users.dto import CreateUserDto
from tests.fakes.telegram_bot import FakeBotSession, refusal, use_fake_bot
from tests.modules.tobevpn.conftest import HEADERS

REFERRALS = "/api/referrals"
AT = datetime(2026, 12, 1, 10, 30, 15, 120000, tzinfo=timezone.utc)


@pytest.fixture
async def bot(session) -> None:
    settings = SettingsRepository(session)
    await settings.update_bot_settings(UpdateBotSettingsDto(token="1:secret"))
    await settings.set_bot_username("shop_bot")


@pytest.fixture
def add_user(user_repository):
    async def add(telegram_id, name):
        return await user_repository.create(CreateUserDto(name=name, telegram_id=telegram_id))

    return add


@pytest.fixture
async def owner(add_user):
    return await add_user(123, "owner")


@pytest.fixture
def link(session, referral_repository):
    async def add(referrer, referred, level=1):
        edge = await referral_repository.create_referral(
            referrer_id=referrer.id, referred_id=referred.id, level=level
        )
        await session.execute(
            text("UPDATE public.referrals SET created_at=:at WHERE id=:id"),
            {"at": AT, "id": edge.id},
        )

    return add


async def test_answer(client, device, bot, owner, add_user, link):
    await link(await add_user(50, "Referrer"), owner)
    first, second = await add_user(51, "Имя <b>"), await add_user(None, "Web")
    await link(owner, first, 2)
    await link(owner, second, 2)
    # an invitee's own invitee isn't in the list
    await link(first, await add_user(53, "Deeper"), 3)

    body = (await client.get(REFERRALS, headers=HEADERS)).json()
    at = "2026-12-01T10:30:15.120000Z"
    assert body == {
        "success": True,
        "data": {
            "referral_code": owner.referral_code,
            "referral_url": f"https://t.me/shop_bot?start=ref_{owner.referral_code}",
            "referrer": {"telegram_id": 50, "display_name": "Referrer"},
            "total": 2,
            # equal dates: the later row first
            "referals": [
                {"telegram_id": None, "display_name": "Web", "level": 2, "created_at": at},
                {"telegram_id": 51, "display_name": "Имя <b>", "level": 2, "created_at": at},
            ],
            "limit": 20,
            "offset": 0,
        },
    }


async def test_pages(client, device, bot, owner, add_user, link):
    for number in range(3):
        await link(owner, await add_user(60 + number, str(number)))

    async def page(limit, offset):
        params = {"limit": limit, "offset": offset, "telegram_id": 60}
        data = (await client.get(REFERRALS, headers=HEADERS, params=params)).json()["data"]
        assert (data["limit"], data["offset"], data["total"]) == (limit, offset, 3)
        assert data["referrer"] is None
        return [row["display_name"] for row in data["referals"]]

    assert await page(2, 0) == ["2", "1"]
    assert await page(2, 2) == ["0"]
    assert await page(100, 9) == []
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        response = await client.get(REFERRALS, headers=HEADERS, params=params)
        assert response.status_code == 422


async def test_deleted_accounts_are_left_out(client, device, bot, owner, add_user, link, session):
    referrer, invited = await add_user(50, "Referrer"), await add_user(51, "Invited")
    await link(referrer, owner)
    await link(owner, invited)
    await session.execute(
        text("UPDATE public.users SET deleted_at=now() WHERE id IN (:a,:b)"),
        {"a": referrer.id, "b": invited.id},
    )
    data = (await client.get(REFERRALS, headers=HEADERS)).json()["data"]
    assert (data["referrer"], data["total"], data["referals"]) == (None, 0, [])


async def test_no_account(client, device, bot, session, user_repository):
    missing = {"code": "NOT_FOUND", "detail": "Current Remnashop user not found"}
    response = await client.get(REFERRALS, headers=HEADERS)
    assert (response.status_code, response.json()) == (404, missing)
    owner = await user_repository.create(CreateUserDto(name="owner", telegram_id=123))
    await session.execute(
        text("UPDATE public.users SET deleted_at=now() WHERE id=:id"), {"id": owner.id}
    )
    assert (await client.get(REFERRALS, headers=HEADERS)).status_code == 404


async def test_unknown_bot_name(client, device, owner, session, monkeypatch):
    monkeypatch.setattr(telegram_status, "_USERNAME_CACHE", {})
    monkeypatch.setattr(telegram_status, "_USERNAME_FAILED_UNTIL", {})
    assert (await client.get(REFERRALS, headers=HEADERS)).status_code == 502
    await SettingsRepository(session).update_bot_settings(UpdateBotSettingsDto(token="1:secret"))
    fake = use_fake_bot(monkeypatch, FakeBotSession({"getMe": refusal(401, "Unauthorized")}))
    assert (await client.get(REFERRALS, headers=HEADERS)).status_code == 502
    fake.replies["getMe"] = {"username": "asked_bot"}
    telegram_status._USERNAME_FAILED_UNTIL.clear()
    data = (await client.get(REFERRALS, headers=HEADERS)).json()["data"]
    assert data["referral_url"].startswith("https://t.me/asked_bot?start=ref_")

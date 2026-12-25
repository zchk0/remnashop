import json
from datetime import datetime, timezone
from typing import Optional

import pytest
from sqlalchemy import text

from app.core.enums import PromocodeRewardType
from app.modules.promocodes.availability import claim_activation
from app.modules.promocodes.dto import CreatePromocodeDto
from app.modules.users.dto import CreateUserDto
from tests.modules.tobevpn.conftest import HEADERS, PATH

AT = datetime(2026, 12, 1, 10, 30, 15, 120000, tzinfo=timezone.utc)


@pytest.fixture
async def owner(user_repository) -> int:
    return (await user_repository.create(CreateUserDto(name="owner", telegram_id=123))).id


@pytest.fixture
def activate(session, promocode_repository):
    async def add(
        user_id: int, code: str, snapshot: Optional[dict] = None, status: str = "APPLIED"
    ) -> int:
        promocode = await promocode_repository.create(
            CreatePromocodeDto(code=code, reward_type=PromocodeRewardType.DURATION, reward=30)
        )
        return await session.scalar(
            text("""
                INSERT INTO tobevpn.promocode_activations
                (promocode_id,user_id,activated_at,code_snapshot,reward_type_snapshot,
                 reward_snapshot,plan_snapshot,status)
                VALUES (:promocode,:user_id,:at,:code,'DURATION',30,
                        CAST(:snapshot AS jsonb),:status) RETURNING id
            """),
            {
                "promocode": promocode.id,
                "user_id": user_id,
                "at": AT,
                "code": code,
                "snapshot": json.dumps(snapshot) if snapshot is not None else None,
                "status": status,
            },
        )

    return add


async def test_history_format_and_order(client, device, owner, activate, session):
    first = await activate(owner, "FIRST")
    second = await activate(owner, "SECOND", {"name": "Plan", "duration": 30, "id": 7})
    third = await activate(owner, "THIRD", {})
    await activate(owner, "PENDING", status="PENDING")
    # a promocode renamed later doesn't rewrite the history
    await session.execute(text("UPDATE public.promocodes SET code='RENAMED' WHERE code='SECOND'"))

    body = (await client.get(PATH, headers=HEADERS)).json()
    data = body.pop("data")
    assert body == {"success": True}
    rows = data.pop("promocodes")
    assert data == {
        "telegram_id": 123,
        "effective_discount_percent": 0,
        "total": 3,
        "limit": 100,
        "offset": 0,
    }
    # equal dates: the later row first
    assert [row["activation_id"] for row in rows] == [third, second, first]
    assert rows[1].pop("promocode_id")
    assert rows[1] == {
        "activation_id": second,
        "code": "SECOND",
        "reward_type": "DURATION",
        "reward": 30,
        "plan_snapshot": {"name": "Plan", "duration": 30},
        "activated_at": "2026-12-01T10:30:15.120000+00:00",
    }
    assert rows[0]["plan_snapshot"] == {"name": None, "duration": None}
    assert rows[2]["plan_snapshot"] is None


async def test_pages(client, device, owner, activate):
    ids = [await activate(owner, f"CODE{number}") for number in range(3)]

    async def page(limit: int, offset: int) -> tuple[list[int], int]:
        params = {"limit": limit, "offset": offset}
        data = (await client.get(PATH, headers=HEADERS, params=params)).json()["data"]
        assert (data["limit"], data["offset"]) == (limit, offset)
        return [row["activation_id"] for row in data["promocodes"]], data["total"]

    assert await page(2, 0) == ([ids[2], ids[1]], 3)
    assert await page(2, 2) == ([ids[0]], 3)
    assert await page(2, 50) == ([], 3)


async def test_only_own_activations(client, device, owner, activate, user_repository):
    stranger = await user_repository.create(CreateUserDto(name="stranger", telegram_id=124))
    await activate(stranger.id, "STRANGER")
    response = await client.get(PATH, headers=HEADERS, params={"telegram_id": 124, "user_id": 124})
    assert response.json()["data"] == {
        "telegram_id": 123,
        "effective_discount_percent": 0,
        "total": 0,
        "limit": 100,
        "offset": 0,
        "promocodes": [],
    }


@pytest.mark.parametrize(
    ("personal", "purchase", "shown"), [(0, 0, 0), (20, 0, 20), (10, 35, 35), (100, 5, 100)]
)
async def test_history_shows_the_larger_discount(
    client, device, owner, session, personal, purchase, shown
):
    await session.execute(
        text("UPDATE users SET personal_discount=:personal, purchase_discount=:purchase"),
        {"personal": personal, "purchase": purchase},
    )

    data = (await client.get(PATH, headers=HEADERS)).json()["data"]

    assert data["effective_discount_percent"] == shown


@pytest.mark.parametrize(("active", "shown"), [(True, 40), (False, 15)])
async def test_a_discount_of_an_ended_promocode_is_not_shown(
    client, device, owner, session, promocode_repository, active, shown
):
    promocode = await promocode_repository.create(
        CreatePromocodeDto(
            code="SALE", reward_type=PromocodeRewardType.PERSONAL_DISCOUNT, reward=40
        )
    )
    await session.execute(
        text("UPDATE promocodes SET is_active=:active WHERE id=:id"),
        {"active": active, "id": promocode.id},
    )
    await session.execute(
        text("""UPDATE users SET personal_discount=40, personal_discount_promocode_id=:id,
                purchase_discount=15"""),
        {"id": promocode.id},
    )
    session.expire_all()

    data = (await client.get(PATH, headers=HEADERS)).json()["data"]

    assert data["effective_discount_percent"] == shown


async def test_activation_through_telegram_shows_at_once(
    client, device, owner, promocode_repository
):
    promocode = await promocode_repository.create(
        CreatePromocodeDto(code="BOT", reward_type=PromocodeRewardType.DURATION, reward=3)
    )
    await claim_activation(
        promocode_repository, promocode_id=promocode.id, user_id=owner, subscription_id=None
    )
    data = (await client.get(PATH, headers=HEADERS)).json()["data"]
    assert [row["code"] for row in data["promocodes"]] == ["BOT"]


@pytest.mark.parametrize("deleted", [False, True])
async def test_missing_user(client, device, user_repository, session, deleted):
    if deleted:
        user = await user_repository.create(CreateUserDto(name="gone", telegram_id=123))
        await session.execute(
            text("UPDATE public.users SET deleted_at=now() WHERE id=:id"), {"id": user.id}
        )
    response = await client.get(PATH, headers=HEADERS)
    assert response.status_code == 404
    assert response.json() == {
        "code": "USER_NOT_FOUND",
        "detail": {"code": "USER_NOT_FOUND", "message": "User not found"},
    }


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"limit": "x"}, {"offset": -1}])
async def test_invalid_page(client, device, owner, params):
    response = await client.get(PATH, headers=HEADERS, params=params)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "REQUEST_INVALID"
    assert [set(item) for item in body["detail"]] == [{"loc", "msg", "type"}]

import datetime
from datetime import timedelta, timezone
from typing import AsyncIterator

import httpx
import pytest
from dishka import AsyncContainer
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.constants import API_V1
from app.core.db.uow import UnitOfWork
from app.core.enums import Locale, Role, SessionAudience
from app.core.security import create_access_token, hash_password, hash_refresh_token
from app.modules.auth.dto import CreateSessionDto
from app.modules.auth.repository import SessionRepository
from app.modules.users.dto import CreateUserDto
from app.modules.users.repository import UserRepository


@pytest.fixture
async def client(
    test_container: AsyncContainer, api_app: FastAPI
) -> AsyncIterator[httpx.AsyncClient]:
    api_app.state.dishka_container = test_container
    transport = httpx.ASGITransport(app=api_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


@pytest.fixture
async def owner_headers(
    user_repository: UserRepository,
    session_repository: SessionRepository,
    uow: UnitOfWork,
    config: AppConfig,
) -> dict[str, str]:
    async with uow:
        user = await user_repository.create(
            CreateUserDto(
                login="promotest",
                password_hash=await hash_password("x", config.crypt_key.get_secret_value()),
                name="promotest",
                role=Role.OWNER,
                language=Locale.EN,
            )
        )
        session = await session_repository.create(
            CreateSessionDto(
                user_id=user.id,
                refresh_token_hash=hash_refresh_token("test-refresh-token-promo"),
                ip_address="127.0.0.1",
                user_agent=None,
                expires_at=datetime.datetime.now(timezone.utc) + timedelta(days=30),
                audience=SessionAudience.DASHBOARD,
            )
        )
        await uow.commit()
    token = create_access_token(user.id, session.id, config.jwt_secret.get_secret_value())
    return {"Authorization": f"Bearer {token}"}


async def test_delete_waits_for_the_reward_and_then_releases_the_code(
    client: httpx.AsyncClient, owner_headers: dict[str, str], session: AsyncSession, uow: UnitOfWork
) -> None:
    url = f"{API_V1}/promocodes"
    payload = {"code": "INPROGRESS", "reward_type": "DURATION", "reward": 7}
    created = await client.post(url, headers=owner_headers, json=payload)
    promo_id = created.json()["id"]
    async with uow:
        await session.execute(
            text("""
                INSERT INTO tobevpn.promocode_activations
                    (promocode_id, user_id, code_snapshot, reward_type_snapshot, status)
                SELECT :id, id, 'INPROGRESS', 'DURATION', 'REQUIRES_REVIEW'
                  FROM public.users WHERE login = 'promotest'
            """),
            {"id": promo_id},
        )

    blocked = await client.delete(f"{url}/{promo_id}", headers=owner_headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "PROMOCODE_ACTIVATION_PENDING"
    async with uow:
        await session.execute(
            text(
                "UPDATE tobevpn.promocode_activations SET status='APPLIED' WHERE promocode_id=:id"
            ),
            {"id": promo_id},
        )

    assert (await client.delete(f"{url}/{promo_id}", headers=owner_headers)).status_code == 204
    assert (await client.get(f"{url}/{promo_id}", headers=owner_headers)).status_code == 404
    assert (await client.post(url, headers=owner_headers, json=payload)).status_code == 201


async def test_a_null_lifts_a_promocode_limit_and_a_missing_field_keeps_it(
    client: httpx.AsyncClient, owner_headers: dict[str, str]
) -> None:
    created = await client.post(
        f"{API_V1}/promocodes",
        headers=owner_headers,
        json={
            "code": "LIFTME",
            "reward_type": "DURATION",
            "reward": 7,
            "expires_at": "2099-01-01T00:00:00Z",
            "max_activations": 5,
        },
    )
    assert created.status_code == 201

    response = await client.patch(
        f"{API_V1}/promocodes/{created.json()['id']}",
        headers=owner_headers,
        json={"expires_at": None},
    )

    assert response.status_code == 200
    assert (response.json()["expires_at"], response.json()["max_activations"]) == (None, 5)


async def test_an_unknown_plan_in_a_patch_is_a_bad_body_and_an_unknown_promocode_a_404(
    client: httpx.AsyncClient, owner_headers: dict[str, str]
) -> None:
    created = await client.post(
        f"{API_V1}/promocodes",
        headers=owner_headers,
        json={"code": "PLANLIMIT", "reward_type": "DURATION", "reward": 7},
    )

    bad_plan = await client.patch(
        f"{API_V1}/promocodes/{created.json()['id']}",
        headers=owner_headers,
        json={"allowed_plan_ids": [999_999]},
    )
    missing = await client.patch(
        f"{API_V1}/promocodes/999999", headers=owner_headers, json={"is_active": False}
    )

    assert (bad_plan.status_code, bad_plan.json()["code"]) == (400, "PLAN_NOT_FOUND")
    assert missing.status_code == 404


async def test_purchase_discount_minimum_duration_can_be_set_changed_and_cleared(
    client: httpx.AsyncClient, owner_headers: dict[str, str]
) -> None:
    created = await client.post(
        f"{API_V1}/promocodes",
        headers=owner_headers,
        json={
            "code": "THIRTYDAYS",
            "reward_type": "PURCHASE_DISCOUNT",
            "reward": 10,
            "min_purchase_duration_days": 30,
        },
    )
    assert created.status_code == 201
    assert created.json()["min_purchase_duration_days"] == 30
    path = f"{API_V1}/promocodes/{created.json()['id']}"

    for fields, expected in (
        ({"max_activations": 5}, 30),
        ({"min_purchase_duration_days": 90}, 90),
        ({"min_purchase_duration_days": None}, None),
    ):
        response = await client.patch(path, headers=owner_headers, json=fields)
        assert response.status_code == 200
        assert response.json()["min_purchase_duration_days"] == expected


async def test_minimum_duration_requires_a_positive_purchase_discount_term(
    client: httpx.AsyncClient, owner_headers: dict[str, str]
) -> None:
    path = f"{API_V1}/promocodes"
    payload = {"code": "MINIMUM", "reward_type": "PERSONAL_DISCOUNT", "reward": 10}
    invalid_type = await client.post(
        path, headers=owner_headers, json={**payload, "min_purchase_duration_days": 30}
    )
    assert invalid_type.status_code == 400
    assert invalid_type.json()["code"] == "PROMOCODE_MIN_PURCHASE_DURATION_INVALID"

    personal = await client.post(path, headers=owner_headers, json=payload)
    assert personal.status_code == 201
    invalid_patch = await client.patch(
        f"{path}/{personal.json()['id']}",
        headers=owner_headers,
        json={"min_purchase_duration_days": 30},
    )
    assert invalid_patch.status_code == 400
    assert invalid_patch.json()["code"] == "PROMOCODE_MIN_PURCHASE_DURATION_INVALID"

    invalid_term = await client.post(
        path,
        headers=owner_headers,
        json={**payload, "reward_type": "PURCHASE_DISCOUNT", "min_purchase_duration_days": 0},
    )
    assert invalid_term.status_code == 422

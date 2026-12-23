import hashlib
import json
from decimal import Decimal
from typing import AsyncIterator

import httpx
import pytest
from dishka import AsyncContainer
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import PlanAvailability, PlanType
from app.modules.plans.dto import (
    CreatePlanDto,
    PlanAccessDto,
    PlanSquadsDto,
    SetPlanDurationDto,
    UpdatePlanDto,
)
from app.modules.settings.dto import UpdateBotSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.users.dto import CreateUserDto

TOKEN = "fixture-device-token"
PATH = "/api/user/promocodes"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
async def client(
    test_container: AsyncContainer, api_app: FastAPI
) -> AsyncIterator[httpx.AsyncClient]:
    api_app.state.dishka_container = test_container
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://testserver"
    ) as client:
        yield client


async def add_session(session: AsyncSession, device_id: str, token: str) -> None:
    await session.execute(
        text("""
            INSERT INTO tobevpn.device_sessions
            (device_id,access_token_hash,refresh_token_hash,access_expires_at,
             refresh_expires_at,platform,verified_telegram_id)
            VALUES (:device_id,:digest,:device_id,now()+interval '10 minutes',
                    now()+interval '30 days','desktop',123)
        """),
        {
            "device_id": device_id,
            "digest": hashlib.sha256(json.dumps(token).encode()).hexdigest(),
        },
    )


@pytest.fixture
async def device(session: AsyncSession) -> None:
    await add_session(session, "test-device", TOKEN)
    await session.execute(
        text("""
            INSERT INTO tobevpn.linked_devices
            (device_id,telegram_id,panel_user_id,panel_user_uuid,short_uuid,
             anon_traffic_bytes,platform)
            VALUES ('test-device',123,456,'panel','short',0,'android')
        """)
    )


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
def add_plan(plan_repository):
    """On sale in rubles; matches the snapshot of `make_plan_snapshot`."""

    async def add(
        name,
        availability=PlanAvailability.ALL,
        *,
        durations=((30, 500),),
        squads=(),
        trial=False,
        active=True,
    ):
        plan = await plan_repository.create(
            CreatePlanDto(
                public_code=name,
                name=name,
                type=PlanType.BOTH,
                traffic_limit=100,
                device_limit=3,
                is_trial=trial,
            )
        )
        await plan_repository.set_durations(
            plan.id,
            [
                SetPlanDurationDto(days=days, order_index=index, base_price=Decimal(price))
                for index, (days, price) in enumerate(durations)
            ],
        )
        await plan_repository.update_squads(
            plan.id, PlanSquadsDto(internal_squads=list(squads), external_squad=None)
        )
        await plan_repository.update_access(
            plan.id,
            PlanAccessDto(availability=availability, allowed_telegram_ids=[], allowed_emails=[]),
        )
        await plan_repository.update(UpdatePlanDto(plan_id=plan.id, is_active=active))
        return plan.id

    return add

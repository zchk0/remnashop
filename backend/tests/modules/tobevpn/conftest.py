import hashlib
import json
from typing import AsyncIterator

import httpx
import pytest
from dishka import AsyncContainer
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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

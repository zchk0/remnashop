"""Local panel stand-in for the disposable, loopback-only device API."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import asyncpg
import uvicorn
from loguru import logger
from pilot_tobevpn.app import create_app

from src.infrastructure.services.remnawave_v3 import RemnawaveV3Impl


async def extend(self, reference, end):
    conn = await asyncpg.connect("postgresql://remnashop@127.0.0.1/remnashop")
    try:
        # The test holds the panel response while the other channel attempts a claim.
        await conn.execute("UPDATE test_panel SET calls=calls+1")
        async with asyncio.timeout(25):
            while await conn.fetchval("SELECT paused FROM test_panel"):
                await asyncio.sleep(0.05)
        if await conn.fetchval("SELECT fail FROM test_panel"):
            raise TimeoutError("Simulated panel timeout")
        return SimpleNamespace(
            status="ACTIVE", expire_at=end, subscription_url="https://test.invalid"
        )
    finally:
        await conn.close()


if __name__ == "__main__":
    logger.remove()
    with patch.object(RemnawaveV3Impl, "update_user_expire_at", extend):
        uvicorn.run(
            create_app(), host="127.0.0.1", port=8010, access_log=False, log_level="critical"
        )

"""Database-only proof. Always roll back before the synthetic API process starts."""

import asyncio
import io
import sys
from pathlib import Path

import asyncpg
from loguru import logger
from pilot_tobevpn.app import install

from src.core.config import AppConfig

HERE = Path(__file__).parent
DSN = "postgresql://remnashop@127.0.0.1/remnashop"
PREPARE = (HERE / "prepare.sql").read_text()
APPLY = (HERE / "apply.sql").read_text()


async def check_seed(conn):
    assert not await conn.fetchval("SELECT to_regclass('tobevpn.session_handover')")
    assert await conn.fetchval("""SELECT count(*)=(SELECT count(*) FROM fork_import.sessions)
        AND bool_and(
        revoked_at IS NOT NULL AND push_token IS NULL AND verified_telegram_id IS NULL
        AND integrity_token_hash IS NULL) FROM tobevpn.device_sessions""")


async def main():
    logger.remove()
    config = AppConfig.get()
    assert config.database.host == "127.0.0.1" and not config.tobevpn.fcm_service_account_json
    await install(config)
    conn = await asyncpg.connect(DSN)
    try:
        await check_seed(conn)
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(PREPARE)
            await conn.copy_to_table(
                "transfer_sessions", source=io.BytesIO(sys.stdin.buffer.read()), format="binary"
            )
            await conn.execute(APPLY)
            stats = await conn.fetchrow("""SELECT total,renewable,access_valid,revoked,expired,
                                         verified,registrations FROM tobevpn.session_handover""")
            assert stats["total"] == stats["renewable"] + stats["revoked"] + stats["expired"]
        finally:
            await tx.rollback()
        await check_seed(conn)
        print("ROLLBACK", *stats)  # noqa: T201
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())

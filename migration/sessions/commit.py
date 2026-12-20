"""Commit only in the isolated 1069 staging database created by the migration runner."""

import asyncio
import io
import sys

import asyncpg
from loguru import logger
from pilot_tobevpn.app import install
from src.core.config import AppConfig

from .transfer import APPLY, DSN, PREPARE


async def apply(conn, stream):
    async with conn.transaction():
        await conn.execute(PREPARE)
        await conn.copy_to_table(
            "transfer_sessions", source=io.BytesIO(stream), format="binary"
        )
        await conn.execute(APPLY)
        stats = await conn.fetchrow("""SELECT total,renewable,access_valid,revoked,expired,
            verified,registrations FROM tobevpn.session_handover""")
        if (
            not stats
            or stats["total"]
            != stats["renewable"] + stats["revoked"] + stats["expired"]
        ):
            raise RuntimeError("Handover totals differ")
    return stats


async def main():
    logger.remove()
    config = AppConfig.get()
    if config.database.host != "127.0.0.1" or config.tobevpn.fcm_service_account_json:
        raise RuntimeError("Expected offline staging")
    conn = await asyncpg.connect(DSN)
    try:
        # Only the disposable cluster has this per-run challenge.
        if not await conn.fetchval(
            "SELECT EXISTS(SELECT FROM staging_guard WHERE nonce=$1)", sys.argv[1]
        ):
            raise RuntimeError("Unknown staging target")
        await install(config)
        stream = sys.stdin.buffer.read()
        if len(sys.argv) > 2:
            try:
                await apply(conn, stream[:-100])
            except asyncpg.PostgresError:
                if await conn.fetchval(
                    "SELECT EXISTS(SELECT FROM tobevpn.device_sessions WHERE revoked_at IS NULL)"
                ):
                    raise RuntimeError("Partial session update")
            else:
                raise RuntimeError("Accepted truncated stream")
        stats = await apply(conn, stream)
        try:
            await apply(conn, stream)
        except asyncpg.RaiseError as exc:
            if "Target is not a fresh" not in str(exc):
                raise
        else:
            raise RuntimeError("Session replay accepted")
        await conn.execute("DROP TABLE staging_guard")
        print("COMMIT", *stats)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())

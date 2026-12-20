"""Check a committed handover using only disposable, locally generated credentials."""

import asyncio

import asyncpg
from httpx import ASGITransport, AsyncClient
from loguru import logger
from pilot_tobevpn.app import create_app

from .transfer import APPLY, DSN, HERE, PREPARE, check_seed


async def expect_rejection(conn, statement, reason):
    try:
        async with conn.transaction():
            await conn.execute(statement)
    except asyncpg.RaiseError as exc:
        assert exc.message == reason
    else:
        raise AssertionError("Unexpected handover acceptance")


async def synthetic(conn):
    await check_seed(conn)
    async with conn.transaction():
        await conn.execute(PREPARE)
        await conn.execute((HERE / "fixtures.sql").read_text())
        for invalid in (
            "DELETE FROM pg_temp.transfer_sessions WHERE id=(SELECT min(id) FROM examples);",
            "UPDATE tobevpn.linked_devices SET telegram_id=NULL WHERE device_id=("
            "SELECT linked->>'device_id' FROM pg_temp.transfer_sessions JOIN examples USING(id) "
            "WHERE kind='verified');",
            "UPDATE tobevpn.device_sessions SET session_id=gen_random_uuid() "
            "WHERE id=(SELECT id FROM examples WHERE kind='renew');",
        ):
            await expect_rejection(conn, invalid + APPLY, "Inconsistent session snapshot")
        await conn.execute(APPLY)
        rows = await conn.fetch("""SELECT e.*,s.device_id,s.session_id,d.telegram_id
            FROM examples e JOIN tobevpn.device_sessions s USING(id)
            JOIN tobevpn.linked_devices d USING(device_id)""")
        assert len(rows) == 4
        return {r["kind"]: r for r in rows}


async def test_api(conn, client, cases):
    async def access(token, status):
        res = await client.get("device/notifications", headers={"Authorization": "Bearer " + token})
        assert res.status_code == status

    async def refresh(token, status):
        res = await client.post("device/refresh", json={"refresh_token": token})
        assert res.status_code == status
        if status == 200:
            return res.json()["data"]
        return None

    for kind in ("revoked", "expired"):
        await access(cases[kind]["access"], 401)
        await refresh(cases[kind]["refresh"], 401)

    for kind in ("verified", "renew"):
        case = cases[kind]
        await access(case["access"], 200 if kind == "verified" else 401)
        renewed = await refresh(case["refresh"], 200)
        assert renewed["device_id"] == case["device_id"]
        assert renewed["telegram_id"] == case["telegram_id"]
        await refresh(case["refresh"], 401)
        await access(case["access"], 401)
        await access(renewed["access_token"], 200)
        current = await conn.fetchrow(
            """SELECT session_id,verified_telegram_id,push_token,
             integrity_token_hash FROM tobevpn.device_sessions WHERE id=$1""",
            case["id"],
        )
        assert current["session_id"] == case["session_id"]
        if kind == "verified":
            assert current["verified_telegram_id"] == case["telegram_id"] is not None
            assert current["push_token"] == case["push"]
            assert current["integrity_token_hash"] == "a" * 64
        else:
            assert current["verified_telegram_id"] is None
        headers = {"Authorization": "Bearer " + renewed["access_token"]}
        assert (await client.post("device/logout", headers=headers)).status_code == 200
        await access(renewed["access_token"], 401)
        await refresh(renewed["refresh_token"], 401)
        assert await conn.fetchval(
            """SELECT revoked_at IS NOT NULL AND push_token IS NULL
            AND verified_telegram_id IS NULL FROM tobevpn.device_sessions WHERE id=$1""",
            case["id"],
        )


async def main():
    logger.remove()
    conn = await asyncpg.connect(DSN)
    try:
        cases = await synthetic(conn)
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/") as client,
        ):
            await test_api(conn, client, cases)
        await expect_rejection(conn, PREPARE, "Target is not a fresh 4.3 seed")
        assert not await conn.fetchval("""SELECT EXISTS (SELECT FROM tobevpn.auth_tokens)
            OR EXISTS (SELECT FROM tobevpn.tv_pairing_codes)
            OR EXISTS (SELECT FROM tobevpn.tobevpn_push_deliveries)""")
    finally:
        await conn.close()
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

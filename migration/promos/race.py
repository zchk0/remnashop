"""Run in the 1.2.1 Telegram image. Both applications share only a disposable database."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import asyncpg
import httpx
from app.core.config import AppConfig
from app.core.constants import USER_KEY
from app.core.db.standalone import standalone_session
from app.core.db.uow import UnitOfWork
from app.modules.plans import PlanRepository
from app.modules.promocodes.repository import PromocodeRepository
from app.modules.promocodes.targets import PromocodeTargets
from app.modules.promocodes.usecases.activate_promocode import ActivatePromocodeUseCase
from app.modules.subscriptions import SubscriptionRepository
from app.modules.translations import TranslationRepository
from app.modules.translations.seed import ensure_translations_seeded
from app.modules.users import UserRepository
from app.telegram.i18n import get_translator, read_translator_hub
from app.telegram.routers.promocode import handlers
from loguru import logger


async def telegram(actor, code, hub):
    async with standalone_session(AppConfig.get()) as session:
        users = UserRepository(session)
        user = await users.find_by_id(actor["uid"])
        uow = UnitOfWork(session)
        plans = PlanRepository(session)
        purchase = AsyncMock()
        case = ActivatePromocodeUseCase(
            PromocodeRepository(session),
            SubscriptionRepository(session),
            plans,
            None,
            None,
            None,
            users,
            purchase,
            uow,
            AsyncMock(),
            None,
            PromocodeTargets(plans, None, None, uow),
        )
        manager = SimpleNamespace(
            middleware_data={USER_KEY: user},
            start=AsyncMock(),
            dialog_data={"promo_code": code, "target_subscription_id": actor["sid"]},
        )
        with patch.object(handlers, "answer_notice", new_callable=AsyncMock) as answer:
            await handlers.on_promocode_confirm.__dishka_orig_func__(None, None, manager, case, hub)
        answer.assert_awaited_once()
        result = answer.await_args.args[1]
        runner = get_translator(hub, user)
        for key in ("activated", "already-activated", "not-available", "limit-reached"):
            if result == runner.get("ntf-promocode." + key):
                assert bool(manager.start.await_count) == (key == "activated")
                assert purchase.await_count == (key == "activated")
                return key
        raise AssertionError("Unexpected Telegram response")


async def test(db, client):
    config = AppConfig.get()
    async with standalone_session(config) as session:
        await ensure_translations_seeded(config, TranslationRepository(session))
        await session.commit()
    hub = await read_translator_hub(config)
    await db.execute("""CREATE TABLE IF NOT EXISTS test_panel(calls int,paused bool,fail bool);
          TRUNCATE test_panel; INSERT INTO test_panel VALUES(0,false,false)""")
    rows = await db.fetch("""SELECT u.id uid,u.telegram_id,s.id sid FROM tobevpn.users u
        JOIN tobevpn.subscriptions s ON s.id=u.current_subscription_id
        WHERE NOT u.is_blocked AND NOT u.is_bot_blocked AND u.role='USER'
        AND NOT s.is_trial AND s.status='ACTIVE' AND s.grace_until IS NULL
        AND s.expire_at BETWEEN now()+interval '1 day' AND now()+interval '1 year'
        AND NOT EXISTS (SELECT FROM tobevpn.promocode_activations a
            WHERE a.user_id=u.id AND a.status<>'APPLIED')
        ORDER BY u.id LIMIT 3""")
    a, b, c = map(dict, rows)
    for actor in (a, b, c):
        device = "test-" + uuid4().hex
        response = await client.post(
            "device/bootstrap", json={"device_id": device, "platform": "android"}
        )
        actor["token"] = response.json()["data"]["access_token"]
        await db.execute(
            "UPDATE tobevpn.linked_devices SET telegram_id=$1 WHERE device_id=$2",
            actor["telegram_id"],
            device,
        )

    async def promo(limit=None, reusable=False):
        code = uuid4().hex[:12].upper()
        await db.execute(
            """INSERT INTO public.promocodes
            (code,reward_type,reward,availability,max_activations,is_reusable)
            VALUES($1,'DURATION',3,'ALL',$2,$3)""",
            code,
            limit,
            reusable,
        )
        return code

    async def device(actor, code, rid=None):
        res = await client.post(
            "user/promocodes/activate",
            headers={"Authorization": "Bearer " + actor["token"]},
            json={"code": code, "request_id": str(rid or uuid4())},
        )
        if res.status_code == 503:
            assert res.json()["code"] == "PROMOCODE_TIMEOUT"
        return res.status_code

    async def counts(code, applied, total):
        result = await db.fetchrow(
            """SELECT
            (SELECT count(*) FROM public.promocode_activations WHERE promocode_id=p.id),
            (SELECT count(*) FROM tobevpn.promocode_activations WHERE promocode_id=p.id
              AND status='APPLIED'),
            (SELECT count(*) FROM tobevpn.promocode_activations WHERE promocode_id=p.id)
            FROM public.promocodes p WHERE code=$1""",
            code,
        )
        assert tuple(result) == (applied, applied, total)

    async def expiry(actor):
        return await db.fetchval(
            "SELECT expire_at FROM public.subscriptions WHERE id=$1", actor["sid"]
        )

    code = await promo(2)
    rid = uuid4()
    before = await expiry(a)
    await db.execute("UPDATE test_panel SET paused=true")
    first = asyncio.create_task(device(a, code, rid))
    try:
        async with asyncio.timeout(15):
            while not await db.fetchval("SELECT calls FROM test_panel"):
                if first.done():
                    raise AssertionError(await first)
                await asyncio.sleep(0.05)
        await counts(code, 0, 1)
        assert await telegram(a, code, hub) == "not-available"
        assert await telegram(b, code, hub) == "activated"
        assert await telegram(c, code, hub) == "limit-reached"
        assert await device(c, code) == 400
        await counts(code, 1, 2)
    finally:
        await db.execute("UPDATE test_panel SET paused=false")
        status = await first
    assert status == 200
    await counts(code, 2, 2)
    assert await expiry(a) == before + timedelta(days=3)
    assert await device(a, code, rid) == 200
    assert await device(b, code, rid) == 409
    assert await db.fetchval("SELECT calls FROM test_panel") == 1

    # Competing requests with one idempotency key and a reusable code.
    code = await promo(2, True)
    rid = uuid4()
    before = await expiry(b)
    assert await asyncio.gather(device(b, code, rid), device(b, code, rid)) == [200, 200]
    assert await db.fetchval("SELECT calls FROM test_panel") == 2
    assert await expiry(b) == before + timedelta(days=3)
    await counts(code, 1, 1)
    assert await telegram(b, code, hub) == "activated"
    await counts(code, 2, 2)

    # One remaining place. Hold the shared row until BOTH clients wait for the lock.
    code = await promo(1)
    async with db.transaction():
        await db.fetchval("SELECT id FROM public.promocodes WHERE code=$1 FOR UPDATE", code)
        tg = asyncio.create_task(telegram(b, code, hub))
        api = asyncio.create_task(device(c, code))
        async with asyncio.timeout(12):
            while (
                await db.fetchval("""SELECT count(*) FROM pg_stat_activity
                WHERE datname=current_database() AND wait_event_type='Lock'
                AND query ILIKE '%promocodes%'""")
                < 2
            ):
                await db.execute("SELECT pg_stat_clear_snapshot()")
                assert not tg.done() and not api.done()
                await asyncio.sleep(0.05)
    result = await asyncio.gather(tg, api)
    assert result in (["limit-reached", 200], ["activated", 400])
    await counts(code, 1, 1)

    # Telegram first, then the same user tries to redeem on the device.
    code = await promo()
    assert await telegram(a, code, hub) == "activated"
    assert await telegram(a, code, hub) == "already-activated"
    assert await device(a, code) == 400
    await counts(code, 1, 1)

    # Keep a reservation through a panel timeout. Retry writes the same absolute end.
    code = await promo(1)
    rid = uuid4()
    before = await expiry(c)
    await db.execute("UPDATE test_panel SET fail=true")
    assert await device(c, code, rid) == 503
    await counts(code, 0, 1)
    assert await db.fetchval(
        """SELECT status='PENDING' AND attempt_count=1
        FROM tobevpn.promocode_activations WHERE request_id=$1""",
        rid,
    )
    assert await telegram(a, code, hub) == "limit-reached"
    await db.execute("UPDATE test_panel SET fail=false")
    await db.execute(
        """UPDATE tobevpn.promocode_activations SET next_retry_at=NULL
        WHERE request_id=$1""",
        rid,
    )
    assert await device(c, code, rid) == 200
    await counts(code, 1, 1)
    assert await expiry(c) == before + timedelta(days=3)

    # Require the yearly grant and never allow the same user to redeem it twice.
    code = await promo(None, True)
    pid = await db.fetchval("SELECT id FROM public.promocodes WHERE code=$1", code)
    await db.execute(
        """INSERT INTO tobevpn.promo_flags
        (promocode_id,reset_traffic,yearly_reward_key) VALUES($1,false,$2)""",
        pid,
        code,
    )
    assert await telegram(b, code, hub) == "not-available"
    await db.execute(
        """INSERT INTO tobevpn.yearly_reward_grants(user_id,campaign_year,promocode_id)
        VALUES($1,$2,$3)""",
        b["uid"],
        2026,
        pid,
    )
    assert await telegram(b, code, hub) == "activated"
    assert await telegram(b, code, hub) == "already-activated"
    await counts(code, 1, 1)

    await check_unresolved(db, a, b, hub, promo, counts)


async def check_unresolved(db, a, b, hub, promo, counts):
    # Failed and ambiguous device operations may have already changed the subscription.
    # Neither a different channel nor a direct insert may reclaim that slot.
    for state in ("FAILED", "REQUIRES_REVIEW"):
        code = await promo(1)
        pid = await db.fetchval("SELECT id FROM public.promocodes WHERE code=$1", code)
        await db.execute(
            """INSERT INTO tobevpn.promocode_activations
            (promocode_id,user_id,status,code_snapshot,reward_type_snapshot)
            VALUES($1,$2,$3,$4,'DURATION')""",
            pid,
            a["uid"],
            state,
            code,
        )
        assert await telegram(b, code, hub) == "limit-reached"
        for statement in (
            "INSERT INTO public.promocode_activations(promocode_id,user_id) VALUES($1,$2)",
            """INSERT INTO tobevpn.promocode_activations
                (promocode_id,user_id,code_snapshot,reward_type_snapshot)
                VALUES($1,$2,'test','DURATION')""",
        ):
            try:
                await db.execute(statement, pid, b["uid"])
            except asyncpg.RaiseError as error:
                assert error.message == "PROMOCODE_LIMIT_REACHED"
            else:
                raise AssertionError("Reservation ignored")
        await counts(code, 0, 1)
        await db.execute("DELETE FROM tobevpn.promocode_activations WHERE promocode_id=$1", pid)


async def main():
    logger.remove()
    db = await asyncpg.connect("postgresql://remnashop@127.0.0.1/remnashop")
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8010/api/", timeout=40) as client:
            async with asyncio.timeout(100):
                while True:
                    try:
                        if (await client.get("http://127.0.0.1:8010/health")).status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    await asyncio.sleep(1)
            await test(db, client)
    finally:
        await db.close()
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

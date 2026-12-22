"""Run in the offline, disposable rehearsal namespace only."""

import asyncio
import hashlib
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import asyncpg
import httpx
from httpx import ASGITransport, AsyncClient
from loguru import logger

from src.application.common.dao import UserDao
from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.common.uow import UnitOfWork
from src.application.services.yearly_rewards import YearlyRewardService
from src.core.config import AppConfig
from src.core.enums import BroadcastAudience
from src.infrastructure.database.dao.tobevpn_notification import (
    NotificationDraft,
    ToBeVpnNotificationDao,
)
from src.infrastructure.services.bot import BotService
from src.infrastructure.services.remnawave_v3 import RemnawaveV3Impl

from .app import HERE, create_app, install
from .jobs import deliver, recover


async def main() -> None:
    logger.remove()
    conn = await asyncpg.connect("postgresql://remnashop@127.0.0.1/remnashop")
    assert await conn.fetchval("SELECT count(*) FROM fork_import.assets") == 4
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/") as client,
    ):
        await conn.execute("SET search_path=tobevpn,public")
        await install(AppConfig.get())
        assets = await conn.fetch("SELECT path,digest FROM fork_import.assets")
        assert len(assets) == 4
        for row in assets:
            content = (AppConfig.get().assets_dir / row["path"]).read_bytes()
            assert hashlib.sha256(content).hexdigest() == row["digest"]
        await conn.execute((HERE / "check.sql").read_text())

        async def call(method, path, code=200, **kwargs):
            result = await client.request(method, path, **kwargs)
            assert result.status_code == code, (method, path, result.status_code)
            if code == 200:
                assert result.json()["success"], path
                return result.json().get("data")

        await call("GET", "config")
        await call("GET", "device/notifications", 401)
        for route in ("reset", "revoke"):
            await call("POST", f"panel/sub/test/{route}", 401)
        device = f"pilot-{uuid4()}"
        session = await call(
            "POST", "device/bootstrap", json={"device_id": device, "platform": "android"}
        )
        client.headers["authorization"] = "Bearer " + session["access_token"]
        pair = await call("POST", "tv/pair/create", json={})
        assert (await call("GET", "tv/pair/status", params={"code": pair["code"]}))[
            "status"
        ] == "pending"
        await call("PUT", "device/push-registration", 204, json={"token": str(uuid4())})
        container = app.state.dishka_container
        async with container() as scope:
            notifications = await scope.get(ToBeVpnNotificationDao)
            scheduled = NotificationDraft(
                id=uuid4(),
                title="Later",
                body="Test",
                audience=BroadcastAudience.ALL,
                plan_id=None,
                action=None,
                guests_only=True,
                scheduled_at=datetime.now(timezone.utc) - timedelta(seconds=5),
            )
            await notifications.publish(scheduled, queue_push=True)
            await (await scope.get(UnitOfWork)).commit()
        assert not any(
            row["id"] == str(scheduled.id) for row in await call("GET", "device/notifications")
        )
        await deliver(container)
        await deliver(container)
        await recover(container)
        assert any(
            row["id"] == str(scheduled.id) for row in await call("GET", "device/notifications")
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM tobevpn_push_deliveries "
                "WHERE notification_id=$1 AND device_id=$2",
                scheduled.id,
                device,
            )
            == 1
        )
        item = uuid4()
        await conn.execute(
            """INSERT INTO tobevpn_notifications
        (id,title,body,is_public,guests_only,published_at,expires_at)
        VALUES ($1,'Test','Body',false,true,now(),now()+interval '1 hour')""",
            item,
        )
        assert any(row["id"] == str(item) for row in await call("GET", "device/notifications"))
        await call("POST", f"device/notifications/{item}/read")
        await install(AppConfig.get())
        refresh = {"refresh_token": session["refresh_token"]}
        renewed = await call("POST", "device/refresh", json=refresh)
        await call("POST", "device/refresh", 401, json=refresh)
        await call("GET", "device/notifications", 401)
        client.headers["authorization"] = "Bearer " + renewed["access_token"]
        assert (await call("GET", f"device/notifications/{item}"))["read_at"]
        identity = await conn.fetchval("""SELECT u.telegram_id FROM users u
        JOIN promocode_activations a ON a.user_id=u.id
        WHERE NOT u.is_blocked AND u.current_subscription_id IS NOT NULL
        AND u.role='USER' ORDER BY u.id LIMIT 1""")
        mock_user = SimpleNamespace(
            uuid=None,
            id=2099000999,
            short_uuid="demo",
            telegram_id=identity,
            hwid_device_limit=0,
            description="",
            lifetime_used_traffic_bytes=0,
        )
        with (
            patch(
                "src.web.endpoints.devices._get_anonymous_panel_user_by_device_id",
                return_value=None,
            ),
            patch.object(RemnawaveV3Impl, "get_user_by_username", return_value=None),
            patch.object(RemnawaveV3Impl, "get_users_by_telegram_id", return_value=[mock_user]),
            patch.object(RemnawaveV3Impl, "get_devices", return_value=[]),
            patch.object(
                BotService, "_get_bot_redirect_url", return_value="https://t.me/placeholder"
            ),
        ):
            token = "pilot_" + uuid4().hex
            await call("POST", "auth/request", json={"auth_token": token})
            payload = {"telegram_id": identity, "token": token}
            url = "http://test/internal/device-start"
            assert (await client.post(url, json=payload)).status_code == 403
            private = {"authorization": "Bearer " + os.environ["PILOT_DEVICE_KEY"]}
            assert (await client.post(url, json=payload, headers=private)).json().get("text")
            assert (await call("GET", "auth/status", params={"token": token}))[
                "status"
            ] == "completed"
            assert (await client.post(url, json=payload, headers=private)).json() == {}
            tv = await call(
                "POST", "device/bootstrap", json={"device_id": "pilot-tv-" + uuid4().hex}
            )
            tv_header = {"authorization": "Bearer " + tv["access_token"]}
            code = (await call("POST", "tv/pair/create", headers=tv_header, json={}))["code"]
            await call("POST", "tv/pair/confirm", json={"code": code})
            assert (await call("GET", "tv/pair/status", params={"code": code}))[
                "status"
            ] == "completed"
            await call("POST", "tv/pair/confirm", 409, json={"code": code})
            await call("GET", "referrals")

            # Exercise the adapter as an older phone with a private pricing response.
            batches = []

            async def simulated_prices(_, url, *, headers, json):
                assert url == "http://api:5000/internal/device-quotes"
                assert httpx.Headers(headers) == httpx.Headers(private)
                assert json["plans"] and json["user_id"] > 0
                batches.append(json["plans"])
                return httpx.Response(
                    200,
                    request=httpx.Request("POST", url),
                    json={
                        "cacheable": True,
                        "plans": {
                            str(plan["plan_id"]): {
                                "username": "test_bot",
                                "methods": {
                                    str(days): [{"final_amount": "600.00"}]
                                    for days in plan["days"]
                                },
                            }
                            for plan in json["plans"]
                        }
                    },
                )

            with (
                patch.dict(os.environ, PILOT_QUOTES_ENABLED="1"),
                patch.object(AsyncClient, "post", simulated_prices),
            ):
                offer = await call("GET", "purchase/plans")
                assert offer["plans"]
                repeated = await call("GET", "purchase/plans")
                assert repeated["plans"] == offer["plans"]
                assert len(batches) == 1
                assert [p["plan_id"] for p in batches[0]] == [
                    p["id"] for p in offer["plans"] if p["durations"]
                ]
                assert all("_device_quote" not in p and "_price_state" not in p for p in offer["plans"])
                for plan in offer["plans"]:
                    for item in plan["durations"]:
                        assert item["payment_methods"] == [{"final_amount": "600.00"}]
                        assert item["bot_payment_url"].startswith("https://t.me/test_bot?start=")
            unavailable = await call("GET", "purchase/plans")
            assert not any(
                d["payment_methods"] for plan in unavailable["plans"] for d in plan["durations"]
            )
            await call("GET", "subscription/current-plan")
        assert all(row["id"] != str(item) for row in await call("GET", "device/notifications"))
        await call("GET", "user/promocodes")
        gift = await conn.fetchval(
            "SELECT code FROM promocodes WHERE yearly_reward_key IS NOT NULL LIMIT 1"
        )
        await call(
            "POST", "user/promocodes/activate", 400, json={"code": gift, "request_id": str(uuid4())}
        )
        stats = await call("GET", "user/stats/yearly", params={"year": 2024})
        assert {
            "traffic_lifetime_bytes",
            "traffic_percentile",
            "purchase_count",
            "registered_at",
        } <= stats.keys()
        at = datetime(2027, 1, 1, tzinfo=timezone.utc)
        async with container() as scope:
            paid = await conn.fetchval(
                """SELECT u.telegram_id FROM users u JOIN subscriptions s
                ON u.current_subscription_id=s.id
                JOIN transactions t ON t.issued_subscription_id=s.id
                WHERE NOT u.is_blocked AND NOT s.is_trial AND s.status='ACTIVE' AND s.expire_at>$1
                AND t.status='COMPLETED' AND t.plan_snapshot->>'id'=s.plan_snapshot->>'id'
                AND NOT t.is_test AND t.fulfilled_at>=s.created_at ORDER BY u.id LIMIT 1""",
                at,
            )
            owner = await (await scope.get(UserDao)).get_by_telegram_id(paid)
            yearly = await (await scope.get(UserStatisticsDao)).get_yearly_stats(
                owner.id, at.replace(year=2026), at
            )
            service = await scope.get(YearlyRewardService)
            reward = await service.get_reward(owner, 2026, yearly, at)
            assert reward and reward == await service.get_reward(owner, 2026, yearly, at)
            assert await service.get_reward(owner, 2025, yearly, at) is None

        await call("POST", "device/logout")
        await call("GET", "device/notifications", 401)
    await conn.close()
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

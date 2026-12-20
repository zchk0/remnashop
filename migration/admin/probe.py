"""Verify dashboard readings against the imported snapshot, using only local credentials."""

import asyncio
import os
import sys
from datetime import datetime
from decimal import Decimal

from app.api.__main__ import build_application
from app.core.config import AppConfig
from app.core.db.standalone import standalone_session
from httpx import ASGITransport, AsyncClient
from loguru import logger
from sqlalchemy import text

PERIOD = {"period_from": "2023-01-01", "period_to": "2026-12-20"}
SNAPSHOTS = {3421: (654, 144451), 3569: (682, 151364)}


async def call(client, method, path, status=200, **kwargs):
    response = await client.request(method, path, **kwargs)
    if response.status_code != status:
        sys.stderr.write(
            f"ERROR:  rehearsal: {method} {path}: {response.status_code}, expected {status}\n"
        )
        raise AssertionError((method, path, response.status_code, status))
    return response.json() if response.content else None


async def verify_accounting(client, session):
    status_counts = dict(
        (
            await session.execute(
                text("""SELECT status::text, count(*) FROM transactions
            WHERE NOT is_test GROUP BY status""")
            )
        ).all()
    )
    user_count = await session.scalar(text("SELECT count(*) FROM users WHERE role='USER'"))
    payments, rubles = SNAPSHOTS[user_count]
    paid = {"RUB": Decimal(rubles), "XTR": Decimal("6439"), "USD": Decimal("0.30")}
    orders = await call(client, "GET", "transactions/summary")
    assert (orders["total_count"], orders["paid_count"]) == (sum(status_counts.values()), payments)
    assert Decimal(orders["refunded_amount"]) == 0
    amounts = await call(client, "GET", "analytics/overview", params=PERIOD)
    assert {key: Decimal(value) for key, value in amounts["revenue_by_currency"].items()} == paid
    revenue = await call(
        client, "GET", "analytics/revenue", params={**PERIOD, "granularity": "month"}
    )
    totals = revenue["totals"]
    assert totals["payments"] == payments and totals["refunds"] == 0
    # 1.2.1 initially stores nominal amounts as anchors for orders without a historical rate.
    # The per-currency amounts above are the accounting control until those orders are rated.
    assert revenue["report_currency"] == "RUB"
    assert Decimal(totals["revenue"]) == sum(paid.values())
    assert sum(row["canceled"] for row in revenue["gateways"]) == status_counts["CANCELED"]
    assert sum(row["failed"] for row in revenue["gateways"]) == 0
    funnel = await call(client, "GET", "analytics/funnel", params=PERIOD)
    registered = next(step for step in funnel["steps"] if step["key"] == "registered")
    assert registered["count"] == user_count
    for path in ("trial", "retention", "sources", "promocodes", "cohorts"):
        await call(client, "GET", "analytics/" + path, params=PERIOD)
    # Keep currencies and unit prices as recorded. No rate was carried for these old orders.
    unrated = await session.scalar(
        text("SELECT count(*) FROM transactions WHERE status='PAID' AND anchor_unrated")
    )
    assert unrated > 0
    print(  # noqa: T201
        f"Accounting: {orders['total_count']} visible orders, {payments} payments, "
        f"0 refunds, {user_count} registrations, {unrated} unrated"
    )
    return user_count


async def verify_timezone(client):
    initial = await call(client, "GET", "settings/timezone")
    assert initial["timezone"] == "UTC"
    await call(client, "PATCH", "settings/shop", json={"timezone": "Asia/Novosibirsk"})
    period = await call(
        client,
        "GET",
        "analytics/revenue",
        params={"period_from": "2026-12-01", "period_to": "2026-12-15"},
    )
    assert datetime.fromisoformat(period["period"]["start"]) == datetime.fromisoformat(
        "2026-11-30T17:00:00+00:00"
    )
    assert datetime.fromisoformat(period["period"]["end"]) == datetime.fromisoformat(
        "2026-12-15T17:00:00+00:00"
    )
    await call(client, "PATCH", "settings/shop", json={"timezone": initial["timezone"]})


async def verify_gateway_settings(client):
    path = "gateways"
    original = await call(client, "GET", path)
    assert not any(item["is_active"] or item["is_recommended"] for item in original["items"])
    order = [item["type"] for item in original["items"]]
    changed = [order[1], order[0], *order[2:]]
    await call(client, "POST", path + "/actions/reorder", json={"types": changed})
    actual = await call(client, "GET", path)
    assert [item["type"] for item in actual["items"]] == changed
    await call(client, "POST", path + "/actions/reorder", json={"types": order})
    for kind in ("PLATEGA", "VALUTIX"):
        await call(client, "PUT", path + "/recommended", json={"gateway_type": kind})
        actual = await call(client, "GET", path)
        assert [item["type"] for item in actual["items"] if item["is_recommended"]] == [kind]
    await call(client, "DELETE", path + "/recommended")
    assert not any(item["is_recommended"] for item in (await call(client, "GET", path))["items"])


async def verify_appearance(client):
    dashboard = await call(client, "GET", "appearance/dashboard")
    cabinet = await call(client, "GET", "appearance/cabinet")
    assert not any(item["snow_enabled"] for item in (dashboard, cabinet))
    changed = await call(
        client,
        "PATCH",
        "settings/appearance/dashboard",
        json={"snow_enabled": True, "snow_drifts_enabled": True, "shader_enabled": False},
    )
    assert changed["snow_enabled"] and changed["snow_drifts_enabled"]
    assert not changed["shader_enabled"]
    assert await call(client, "GET", "appearance/cabinet") == cabinet
    await call(
        client,
        "PATCH",
        "settings/appearance/dashboard",
        json={
            key: dashboard[key] for key in ("snow_enabled", "snow_drifts_enabled", "shader_enabled")
        },
    )


async def verify_merge_guard(client, session):
    source = await session.scalar(
        text("""SELECT u.id FROM users u
        JOIN tobevpn.linked_devices d ON u.telegram_id=d.telegram_id
        WHERE u.role='USER' AND NOT u.is_blocked ORDER BY u.id LIMIT 1""")
    )
    target = await session.scalar(
        text("""SELECT id FROM users WHERE role='USER'
        AND NOT is_blocked AND id<>:source ORDER BY id LIMIT 1"""),
        {"source": source},
    )
    path = f"users/{target}"
    preview = await call(client, "GET", path + "/merge-preview", params={"source_id": source})
    denied = await call(
        client,
        "POST",
        path + "/actions/merge",
        400,
        json={
            "source_id": source,
            "fingerprint": preview["fingerprint"],
            "choices": {row["key"]: row["forced"] or "target" for row in preview["conflicts"]},
        },
    )
    assert denied["code"] == "MERGE_FORK_DATA"
    assert await session.scalar(
        text("SELECT deleted_at IS NULL FROM users WHERE id=:source"), {"source": source}
    )


async def main():
    logger.remove()
    config = AppConfig.get()
    assert (config.database.host, config.database.name) == ("127.0.0.1", "remnashop")
    credentials = {
        "login": os.environ["PILOT_DASHBOARD_LOGIN"],
        "password": os.environ["PILOT_DASHBOARD_PASSWORD"],
    }
    app = build_application(config)
    async with (
        standalone_session(config) as session,
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://rehearsal.invalid/api/v1/"
        ) as client,
    ):
        assert await session.scalar(
            text("SELECT owner_claim_pending FROM oauth_settings WHERE id=1")
        )
        user = await call(client, "POST", "auth/bootstrap", 201, json=credentials)
        client.headers["Authorization"] = "Bearer " + user["access_token"]
        user_count = await verify_accounting(client, session)
        customers = await call(
            client, "GET", "users", params={"sort": "last_seen", "descending": True, "page_size": 5}
        )
        assert customers["total"] == user_count and len(customers["items"]) == 5
        assert all("last_seen_at" in row for row in customers["items"])
        await verify_timezone(client)
        await verify_gateway_settings(client)
        await verify_appearance(client)
        await verify_merge_guard(client, session)
        summary = (
            await session.execute(
                text("""SELECT count(*), count(telegram_id), sum(anon_traffic_bytes)
                FROM tobevpn.linked_devices""")
            )
        ).one()
        original = (
            await session.execute(
                text("""SELECT count(*), count(telegram_id), sum(anon_traffic_bytes)
                FROM fork_import.devices""")
            )
        ).one()
        assert tuple(summary) == tuple(original)
        assert await session.scalar(
            text("""SELECT
            (SELECT count(*) FROM tobevpn.device_sessions) =
            (SELECT count(*) FROM fork_import.sessions)""")
        )
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

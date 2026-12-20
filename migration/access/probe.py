"""Check the real dashboard routes in a disposable API container."""

import asyncio
import secrets

from app.api.__main__ import build_application
from app.core.config import AppConfig
from app.core.constants import API_V1, CABINET_PROXY_SECRET_HEADER, CSRF_COOKIE_NAME
from app.core.db.standalone import standalone_session
from app.core.enums import SessionAudience
from app.modules.auth.session_issuer import SessionIssuer
from dishka import Scope
from httpx import ASGITransport, AsyncClient
from loguru import logger
from sqlalchemy import text


def expect(response, status):
    assert response.status_code == status, (
        response.request.method,
        response.request.url.path,
        response.status_code,
        status,
    )
    return response


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def browser(app, ip="127.0.0.1"):
    return AsyncClient(
        transport=ASGITransport(app=app, client=(ip, 44123)),
        base_url="https://rehearsal.invalid" + API_V1 + "/",
        headers={"User-Agent": "Pilot dashboard access check"},
    )


async def claim_owner(dashboard, owner_id):
    landing = expect(await dashboard.get("https://rehearsal.invalid/"), 200)
    assert "text/html" in landing.headers["content-type"]
    status = expect(await dashboard.get("auth/status"), 200).json()
    assert status["is_register_allowed"] and not status["is_login_allowed"]
    credentials = {"login": "pilot-owner-check", "password": "Pilot7-" + secrets.token_urlsafe(24)}
    response = expect(await dashboard.post("auth/bootstrap", json=credentials), 201)
    assert response.json()["id"] == owner_id
    cookies = response.headers.get_list("set-cookie")
    assert any(
        "refresh_token=" in value and "HttpOnly" in value and "Secure" in value for value in cookies
    )
    expect(await dashboard.post("auth/bootstrap", json=credentials), 409)
    status = expect(await dashboard.get("auth/status"), 200).json()
    assert not status["is_register_allowed"] and status["is_login_allowed"]
    login = expect(await dashboard.post("auth/login", json=credentials), 200).json()
    assert login["id"] == owner_id
    csrf = dashboard.cookies[CSRF_COOKIE_NAME]
    refresh = expect(
        await dashboard.post("auth/refresh", headers={"X-CSRF-Token": csrf}), 200
    ).json()
    assert dashboard.cookies[CSRF_COOKIE_NAME] != csrf
    expect(await dashboard.get("auth/sessions", headers=auth(refresh["access_token"])), 200)
    return auth(refresh["access_token"])


async def verify_staff(app, dashboard, headers, staff_id):
    before = expect(await dashboard.get(f"admins/{staff_id}", headers=headers), 200).json()
    assert before["login"] is None
    expect(await dashboard.post(f"admins/{staff_id}/actions/demote", headers=headers), 200)
    login = "pilot-staff-check"
    promoted = expect(
        await dashboard.post(
            "admins/actions/promote", headers=headers, json={"user_id": staff_id, "login": login}
        ),
        200,
    ).json()
    assert promoted["admin"]["id"] == staff_id
    assert promoted["admin"]["telegram_id"] == before["telegram_id"]
    credentials = {"login": login, "password": promoted["password"]}
    async with browser(app) as staff:
        signed_in = expect(await staff.post("auth/login", json=credentials), 200).json()
        credential = auth(signed_in["access_token"])
        expect(await staff.get("transactions", headers=credential), 200)
        expect(await staff.get("gateways", headers=credential), 403)
        expect(
            await dashboard.patch(
                f"admins/{staff_id}",
                headers=headers,
                json={
                    "permission_grants": ["GATEWAYS_VIEW"],
                    "permission_revokes": ["TRANSACTIONS_VIEW"],
                },
            ),
            200,
        )
        expect(await staff.get("gateways", headers=credential), 401)
        signed_in = expect(await staff.post("auth/login", json=credentials), 200).json()
        credential = auth(signed_in["access_token"])
        expect(await staff.get("gateways", headers=credential), 200)
        expect(await staff.get("transactions", headers=credential), 403)


async def verify_api_token(app, dashboard, headers):
    allowed_ip = "192.0.2.25"
    token = expect(
        await dashboard.post(
            "api-tokens",
            headers=headers,
            json={
                "name": "Pilot read access",
                "scopes": ["TRANSACTIONS_VIEW"],
                "expires_in_days": 1,
                "ip_allowlist": [allowed_ip],
            },
        ),
        201,
    ).json()
    credential = auth(token["secret"])
    async with browser(app, allowed_ip) as allowed, browser(app, "192.0.2.26") as denied:
        expect(await allowed.get("transactions", headers=credential), 200)
        expect(await allowed.get("gateways", headers=credential), 403)
        expect(await denied.get("transactions", headers=credential), 401)
        expect(await dashboard.delete(f"api-tokens/{token['token']['id']}", headers=headers), 204)
        expect(await allowed.get("transactions", headers=credential), 401)


async def verify_audiences(app, dashboard, headers, config, owner_id):
    # Even the same owner may have a separate customer session.
    async with app.state.dishka_container(scope=Scope.REQUEST) as request:
        issuer = await request.get(SessionIssuer)
        cabinet = await issuer.issue(owner_id, "127.0.0.1", None, SessionAudience.CABINET)
    expect(await dashboard.get("auth/sessions", headers=auth(cabinet.access_token)), 403)
    proxy = {CABINET_PROXY_SECRET_HEADER: config.cabinet.proxy_secret.get_secret_value()}
    expect(await dashboard.get("auth/status", headers=proxy), 403)
    expect(await dashboard.get("auth/sessions", headers={**headers, **proxy}), 404)
    expect(await dashboard.get("auth/sessions", headers=headers), 200)


async def main():
    logger.remove()
    config = AppConfig.get()
    assert (config.database.host, config.database.name) == ("127.0.0.1", "remnashop")
    async with standalone_session(config) as session:
        assert await session.scalar(text("SELECT count(*) FROM fork_import.source_rows")) == 74245
        assert await session.scalar(
            text("SELECT owner_claim_pending FROM oauth_settings WHERE id=1")
        )
        owner_id = await session.scalar(text("SELECT id FROM users WHERE role='OWNER'"))
        staff_id = await session.scalar(text("SELECT id FROM users WHERE role='ADMIN'"))
    app = build_application(config)
    async with app.router.lifespan_context(app), browser(app) as dashboard:
        headers = await claim_owner(dashboard, owner_id)
        await verify_staff(app, dashboard, headers, staff_id)
        await verify_api_token(app, dashboard, headers)
        await verify_audiences(app, dashboard, headers, config, owner_id)
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

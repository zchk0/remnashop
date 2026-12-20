"""Run the real dashboard routes with the restored copy inside its private namespace."""

import asyncio
import os
import secrets
import sys
from email import policy
from email.parser import BytesParser

from app.api.__main__ import build_application
from app.core.config import AppConfig
from app.core.db.standalone import standalone_session
from httpx import ASGITransport, AsyncClient
from loguru import logger
from sqlalchemy import text


async def call(client, method, path, status=200, **kwargs):
    response = await client.request(method, path, **kwargs)
    if response.status_code != status:
        sys.stderr.write(
            f"ERROR:  rehearsal: {method} {path}: {response.status_code}, want {status}\n"
        )
        raise AssertionError((method, path, response.status_code, status))
    return response.json() if response.content else None


async def assert_inert_state(session):
    assert await session.scalar(
        text("SELECT count(*) FROM broadcast_recipients")
    ) == await session.scalar(
        text("SELECT count(*) FROM fork_import.source_rows WHERE kind='broadcast_messages'")
    )
    assert await session.scalar(text("SELECT count(*) FROM legal_acceptances")) == 0
    assert await session.scalar(text("SELECT count(*) FROM legal_document_revisions")) == 0
    assert not await session.scalar(text("SELECT EXISTS (SELECT FROM push_subscriptions)"))
    assert not await session.scalar(
        text("SELECT EXISTS (SELECT FROM tobevpn.tobevpn_push_deliveries)")
    )
    assert await session.scalar(text("SELECT count(*) FROM tobevpn.tobevpn_notifications")) == 1
    assert (
        await session.scalar(text("SELECT count(*) FROM tobevpn.tobevpn_notification_recipients"))
        == 3
    )
    assert (
        await session.scalar(text("SELECT count(*) FROM tobevpn.tobevpn_notification_reads")) == 1
    )
    assert not await session.scalar(
        text("""SELECT EXISTS (SELECT FROM broadcasts
        WHERE scheduled_at IS NOT NULL OR recall_requested_at IS NOT NULL
           OR status IN ('SCHEDULED','SENDING'))""")
    )
    assert (
        await session.scalar(
            text("""SELECT count(*) FROM fork_import.source_rows
        WHERE kind='tobevpn_notifications' AND nullif(data->'scheduled_delivery','null') IS NOT NULL
    """)
        )
        == 1
    )


async def verify_broadcasts(client, session, expected):
    items = (await call(client, "GET", "broadcasts"))["items"]
    assert len(items) == await session.scalar(
        text("SELECT count(*) FROM fork_import.source_rows WHERE kind='broadcasts'")
    )
    [draft] = [row for row in items if row["status"] == "DRAFT"]
    assert draft["audience"]["available_tasks"] is True
    assert draft["scheduled_at"] is None and draft["contents"]["ru"]["text"]
    assert draft["media_type"] is None
    preview_input = {"audience": draft["audience"], "category": "MARKETING", "delivery": "TELEGRAM"}
    preview = await call(client, "POST", "broadcasts/actions/preview-audience", json=preview_input)
    assert preview["total"] == expected
    await session.execute(
        text("UPDATE tobevpn.settings SET earning=earning||jsonb_build_object('enabled',false)")
    )
    await session.commit()
    disabled = await call(client, "POST", "broadcasts/actions/preview-audience", json=preview_input)
    assert disabled["total"] == 0
    action_path = f"broadcasts/{draft['id']}/actions"
    missing = await call(client, "POST", action_path + "/send", 400, json={})
    assert missing["code"] == "BROADCAST_IMPORTED_MEDIA"
    await session.execute(
        text("UPDATE broadcasts SET audience='{}'::jsonb WHERE id=:id"), {"id": draft["id"]}
    )
    await session.commit()
    widened = await call(client, "POST", action_path + "/send", 409, json={})
    assert widened["code"] == "BROADCAST_IMPORTED_REVIEW"

    for completed in (row for row in items if row["status"] == "COMPLETED"):
        path = f"broadcasts/{completed['id']}"
        receipts = await call(client, "GET", path + "/recipients")
        assert receipts["total"] == completed["total_count"]
        for action in ("retry", "recall", "duplicate"):
            denied = await call(client, "POST", path + "/actions/" + action, 409)
            assert denied["code"] == "BROADCAST_IMPORTED_REVIEW"


async def verify_test_email(api, session):
    recipient = "pilot@example.com"
    envelope = f"<{recipient}>".upper().encode()
    messages = []

    async def receive(reader, writer):
        async def reply(line):
            writer.write(line + b"\r\n")
            await writer.drain()

        try:
            await reply(b"220 pilot.local ESMTP")
            while line := await reader.readline():
                command = line.strip().upper()
                if command.startswith((b"EHLO ", b"MAIL FROM:")):
                    await reply(b"250 pilot.local")
                elif command.startswith(b"RCPT TO:") and envelope in command:
                    await reply(b"250 accepted")
                elif command == b"DATA":
                    await reply(b"354 end with a dot")
                    messages.append(await reader.readuntil(b"\r\n.\r\n"))
                    await reply(b"250 received")
                elif command == b"QUIT":
                    await reply(b"221 closing")
                    break
                else:
                    await reply(b"550 refused")
        finally:
            writer.close()
            await writer.wait_closed()

    # The probe shares the disposable DB network namespace and has only loopback.
    server = await asyncio.start_server(receive, "127.0.0.1", 0)
    async with server:
        await call(
            api,
            "PATCH",
            "settings/email",
            json={
                "host": "127.0.0.1",
                "port": server.sockets[0].getsockname()[1],
                "security": "NONE",
                "from_address": "shop@example.com",
            },
        )
        draft = await call(
            api,
            "POST",
            "broadcasts",
            201,
            json={
                "title": "SMTP rehearsal",
                "default_locale": "en",
                "audience": {},
                "category": "MARKETING",
                "delivery": "EMAIL",
                "email_contents": {"en": {"subject": "SMTP rehearsal", "html": "<p>Test body</p>"}},
            },
        )
        await call(
            api,
            "POST",
            f"broadcasts/{draft['id']}/actions/send-test-email",
            204,
            json={"locale": "en", "to": recipient},
        )

    [raw] = messages
    message = BytesParser(policy=policy.default).parsebytes(raw[:-3])
    assert str(message["To"]) == recipient and message["Subject"] == "SMTP rehearsal"
    assert "Test body" in message.get_body(preferencelist=("html",)).get_content()
    assert await session.scalar(
        text("SELECT count(*) FROM broadcast_recipients")
    ) == await session.scalar(
        text("SELECT count(*) FROM fork_import.source_rows WHERE kind='broadcast_messages'")
    )
    print("Dashboard test email received by local SMTP", flush=True)  # noqa: T201


async def main():
    expected = int(os.environ["PILOT_AUDIENCE_COUNT"])
    logger.remove()
    config = AppConfig.get()
    assert (config.database.host, config.database.name) == ("127.0.0.1", "remnashop")
    app = build_application(config)
    async with (
        standalone_session(config) as session,
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://rehearsal.invalid/api/v1/"
        ) as api,
    ):
        owner = await call(
            api,
            "POST",
            "auth/bootstrap",
            201,
            json={"login": "pilot-delivery", "password": "Pilot7-" + secrets.token_urlsafe(24)},
        )
        api.headers["Authorization"] = "Bearer " + owner["access_token"]
        await assert_inert_state(session)
        await verify_broadcasts(api, session, expected)
        legal = await call(api, "GET", "legal-documents")
        assert {item["kind"] for item in legal["items"]} == {
            "OFFER",
            "USER_AGREEMENT",
            "PRIVACY_POLICY",
            "RECURRING_TERMS",
        }
        assert all(not item["texts"] for item in legal["items"])
        await assert_inert_state(session)
        path = "legal-documents/USER_AGREEMENT/ru"
        first = await call(api, "PUT", path, json={"title": "Rehearsal", "body": "Version one"})
        second = await call(
            api,
            "PUT",
            path,
            json={"title": "Rehearsal", "body": "Version two", "requires_reacceptance": True},
        )
        assert first["revision_id"] != second["revision_id"]
        assert second["requires_reacceptance"] is True
        assert await session.scalar(text("SELECT count(*) FROM legal_document_revisions")) == 2
        assert await session.scalar(text("SELECT count(*) FROM legal_acceptances")) == 0
        await verify_test_email(api, session)
    print("Dashboard import, delivery guards and archived ToBeVPN schedule verified")  # noqa: T201
    print("OK")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

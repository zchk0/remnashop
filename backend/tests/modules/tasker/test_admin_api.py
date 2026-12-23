from datetime import timedelta

import pytest
from sqlalchemy import text

from app.core.constants import API_V1
from app.core.enums import Role, SessionAudience
from app.core.security import create_access_token, hash_refresh_token
from app.core.utils.time import datetime_now
from app.modules.auth.dto import CreateSessionDto
from app.modules.tasker.usecases import ListAvailableTasksUseCase
from app.modules.users.dto import CreateUserDto
from tests.fakes.telegram_bot import refusal
from tests.modules.tasker.conftest import (
    CHANNEL_ID,
    URL,
    claims,
    insert_old_claim,
    save_settings,
)
from tests.modules.tobevpn.test_promocode_activation import events

BASE = f"{API_V1}/tasker"
TASK = {"title": " News ", "channel_id": CHANNEL_ID, "channel_url": URL, "days": 3}


@pytest.fixture
def add_admin(session, user_repository, session_repository, config):
    async def add(role=Role.ADMIN):
        admin = await user_repository.create(
            CreateUserDto(login=role.name.lower(), name="admin", role=role, password_hash="x")
        )
        login = await session_repository.create(
            CreateSessionDto(
                user_id=admin.id,
                refresh_token_hash=hash_refresh_token(role.name),
                ip_address="127.0.0.1",
                user_agent=None,
                expires_at=datetime_now() + timedelta(days=30),
                audience=SessionAudience.DASHBOARD,
            )
        )
        # a refused request rolls back whatever isn't committed
        await session.commit()
        token = create_access_token(admin.id, login.id, config.jwt_secret.get_secret_value())
        return {"Authorization": f"Bearer {token}"}

    return add


@pytest.fixture
def call(client, tasker, telegram, add_admin):
    headers = {}

    async def send(method, path, body=None, *, role=Role.ADMIN):
        if role not in headers:
            headers[role] = await add_admin(role)
        return await client.request(method, f"{BASE}{path}", json=body, headers=headers[role])

    return send


async def test_a_customer_or_a_guest_gets_nothing(client, call):
    assert (await client.get(f"{BASE}/tasks")).status_code == 401
    assert (await call("GET", "/tasks", role=Role.USER)).status_code == 403


async def test_a_task_is_created_edited_and_deleted(session, call):
    created = await call("POST", "/tasks", TASK | {"max_claims": 10, "is_active": True})
    assert created.status_code == 201, created.text
    task = created.json()
    assert (task["title"], task["places_left"], task["is_full"]) == ("News", 10, False)
    path = f"/tasks/{task['id']}"

    changed = await call("PATCH", path, {"max_claims": None, "discount": 15})
    assert changed.status_code == 200, changed.text
    assert (changed.json()["max_claims"], changed.json()["days"]) == (None, 3)
    assert (await call("GET", path)).json() == changed.json()
    assert (await call("PATCH", path, {"is_active": False})).json()["is_active"] is False

    assert (await call("DELETE", path)).status_code == 204
    assert (await call("GET", path)).json()["code"] == "CHANNEL_TASK_NOT_FOUND"
    assert (await call("GET", "/tasks")).json() == {"items": [], "total": 0}
    changes = await events(session, "ChannelTaskChangedEvent")
    assert [event["action"] for event in changes] == ["create", "update", "update", "delete"]
    assert changes[1]["changed_fields"] == ["discount", "max_claims"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"days": 0}, "CHANNEL_TASK_REWARD_REQUIRED"),
        ({"channel_url": "https://example.com/x"}, "CHANNEL_TASK_CHANNEL_INVALID"),
        ({"channel_url": "https://t.me/"}, "CHANNEL_TASK_CHANNEL_INVALID"),
        ({"plan_id": 10**6}, "PLAN_NOT_FOUND"),
        ({"days": 0, "discount": 5, "trial_plan_id": 1}, "CHANNEL_TASK_TRIAL_NEEDS_DAYS"),
    ],
)
async def test_a_wrong_task_is_refused(call, change, code):
    response = await call("POST", "/tasks", TASK | change)
    assert (response.status_code, response.json()["code"]) == (400, code)


async def test_a_trial_plan_is_no_reward(call, add_plan):
    plan_id = await add_plan("Trial", trial=True)
    response = await call("POST", "/tasks", TASK | {"plan_id": plan_id})
    assert response.json()["code"] == "CHANNEL_TASK_PLAN_INVALID"


async def test_the_bot_must_be_an_admin_of_the_channel(call, telegram):
    telegram.replies["getChatMember"] = {"status": "member"}
    response = await call("POST", "/tasks", TASK)
    assert (response.status_code, response.json()["code"]) == (400, "CHANNEL_NOT_ACCESSIBLE")


async def test_the_channel_is_fixed_once_rewards_are_given(session, call, add_task, owner):
    task_id = await add_task(days=3)
    await insert_old_claim(session, task_id, owner.id)
    response = await call("PATCH", f"/tasks/{task_id}", {"channel_id": -100777})
    assert (response.status_code, response.json()["code"]) == (409, "CHANNEL_TASK_CHANNEL_LOCKED")
    # an edit gives nobody a second reward
    assert (await call("PATCH", f"/tasks/{task_id}", {"days": 30})).status_code == 200
    assert len(await claims(session)) == 1


async def test_reset_forgets_the_completed_ones_only(session, call, add_task, add_user, owner):
    task_id = await add_task(days=3)
    await insert_old_claim(session, task_id, owner.id)
    pending = await insert_old_claim(
        session, task_id, (await add_user(777, "other")).id, status="pending"
    )
    response = await call("POST", f"/tasks/{task_id}/actions/reset-completions")
    assert (response.json()["completed_count"], response.json()["claims_count"]) == (0, 1)
    assert [row["id"] for row in await claims(session)] == [pending]


@pytest.mark.parametrize("reference", ["@some_channel", URL, "t.me/some_channel", str(CHANNEL_ID)])
async def test_a_channel_is_found_by_its_name_link_or_id(call, telegram, reference):
    response = await call("POST", "/actions/lookup-channel", {"reference": reference})
    assert response.json() == {
        "channel_id": CHANNEL_ID,
        "title": "Some channel",
        "channel_url": URL,
    }
    [asked] = telegram.called("getChat")
    assert asked["chat_id"] in (CHANNEL_ID, "@some_channel")


async def test_a_channel_lookup_says_why_it_failed(call, telegram):
    async def code(reference="@x"):
        response = await call("POST", "/actions/lookup-channel", {"reference": reference})
        assert response.status_code == 400
        return response.json()["code"]

    assert await code("https://t.me/+AbCdEf") == "CHANNEL_TASK_CHANNEL_INVALID"
    telegram.replies["getChat"] = refusal(400, "chat not found")
    assert await code() == "CHANNEL_NOT_ACCESSIBLE"
    telegram.replies["getChat"] = OSError("silent")
    assert await code() == "CHANNEL_TASK_TELEGRAM_UNAVAILABLE"
    telegram.replies["getChat"] = {"id": -5, "type": "supergroup", "title": "Chat"}
    assert await code() == "CHANNEL_TASK_CHANNEL_INVALID"


async def test_settings_are_merged_into_the_stored_ones(session, call):
    body = {"enabled": False, "allowed_telegram_ids": [5, 3, 5], "button_color": None}
    response = await call("PATCH", "/settings", body)
    assert response.status_code == 200, response.text
    assert response.json()["allowed_telegram_ids"] == [3, 5]
    assert response.json() == (await call("GET", "/settings")).json()
    stored = await session.scalar(text("SELECT earning FROM tobevpn.settings"))
    assert (stored["legacy_key"], stored["enabled"], stored["button_color"]) == (1, False, None)
    assert stored["audience"] == "all"
    [event] = await events(session, "TaskerSettingsChangedEvent")
    assert set(event["changed_fields"]) == {"enabled", "allowed_telegram_ids", "button_color"}


async def test_the_history_reads_old_rows_and_hides_staff(
    session, call, add_task, owner, user_repository
):
    task_id = await add_task(title="Now", days=9)
    await insert_old_claim(session, task_id, owner.id, task_snapshot={"title": "Then"})
    boss = await user_repository.create(
        CreateUserDto(login="boss", name="boss", role=Role.ADMIN, telegram_id=42)
    )
    await insert_old_claim(session, task_id, boss.id)

    page = (await call("GET", f"/claims?task_id={task_id}")).json()
    assert page["total"] == 1
    [item] = page["items"]
    assert (item["task_title"], item["user_id"]) == ("Then", owner.id)
    assert (item["days"], item["discount"], item["reset_traffic"]) == (3, 5, True)
    assert (await call("GET", "/claims?status=pending")).json()["total"] == 0
    assert (await call("GET", "/claims", role=Role.OWNER)).json()["total"] == 2
    stuck = await add_task(days=1)
    await insert_old_claim(session, stuck, boss.id, status="pending")
    assert (await call("GET", "/summary", role=Role.OWNER)).json()["pending_claims"] == 1
    summary = (await call("GET", "/summary")).json()
    assert (summary["completed_total"], summary["completed_today"]) == (2, 2)
    assert (summary["active_tasks"], summary["pending_claims"]) == (2, 0)


async def test_an_admin_retries_a_failed_reward(
    session, call, claim, add_task, add_subscription, owner, panel
):
    await add_subscription()
    task_id = await add_task(days=7)
    panel.broken = ("PATCH /api/users", False)
    await claim(owner, task_id)
    [row] = await claims(session)
    path = f"/claims/{row['id']}/actions/retry"

    assert (await call("POST", path)).json() == {"outcome": "delayed"}
    panel.broken = None
    assert (await call("POST", path)).json() == {"outcome": "done"}
    again = await call("POST", path)
    assert (again.status_code, again.json()["code"]) == (409, "CHANNEL_TASK_CLAIM_COMPLETED")
    assert len(await events(session, "ChannelTaskCompletedEvent")) == 1


async def test_an_old_reservation_can_only_be_closed(session, call, add_task, owner, claim):
    task_id = await add_task(days=7)
    claim_id = await insert_old_claim(session, task_id, owner.id, status="pending")
    retried = await call("POST", f"/claims/{claim_id}/actions/retry")
    assert retried.json()["code"] == "CHANNEL_TASK_CLAIM_NOT_RETRYABLE"
    assert (await call("POST", f"/claims/{claim_id}/actions/close")).status_code == 204
    [row] = await claims(session)
    assert (row["status"], row["subscription_applied"]) == ("completed", False)
    # nothing was given, so nothing is announced
    assert await events(session, "ChannelTaskCompletedEvent") == []
    [event] = await events(session, "ChannelTaskClaimSettledEvent")
    assert event["action"] == "close"


@pytest.mark.parametrize("audience", ["all", "admins", "selected"])
@pytest.mark.parametrize("has_subscription", [True, False])
async def test_the_bot_and_the_broadcast_audience_agree(
    session,
    test_container,
    add_task,
    add_plan,
    add_user,
    add_subscription,
    owner,
    audience,
    has_subscription,
):
    """`tobevpn.broadcast_task_audience` picks who hears about the tasks."""
    await save_settings(session, audience=audience, allowed_telegram_ids=[123])
    if has_subscription:
        await add_subscription()
    other = await add_user(777, "other")
    shapes = (
        {"days": 5},
        {"days": 5, "plan_id": await add_plan("Gift")},
        {"discount": 5},
        {"reset_traffic": True},
        {"discount": 5, "active": False},
        {"discount": 5, "max_claims": 1},
    )
    for shape in shapes:
        await session.execute(text("DELETE FROM tobevpn.channel_claims"))
        await session.execute(text("DELETE FROM tobevpn.channel_tasks"))
        task_id = await add_task(**shape)
        for claimed in (False, True):
            if claimed:
                await insert_old_claim(session, task_id, other.id)
            heard = set(
                await session.scalars(text("SELECT user_id FROM tobevpn.broadcast_task_audience"))
            )
            async with test_container() as request:
                available = await request.get(ListAvailableTasksUseCase)
                shown = {user.id for user in (owner, other) if (await available(user)).tasks}
            assert shown == heard, (shape, claimed)

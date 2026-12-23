import json

import pytest
from sqlalchemy import text

from app.modules.tasker.dto import ClaimTaskRewardDto
from app.modules.tasker.usecases import ClaimTaskRewardUseCase, ResumeTaskRewardsUseCase
from tests.fakes.telegram_bot import FakeBotSession, use_fake_bot
from tests.modules.tobevpn.conftest import add_plan, add_user, bot, client, owner
from tests.modules.tobevpn.test_promocode_activation import (
    add_subscription,
    panel,
    test_container,
)

__all__ = [
    "add_plan",
    "add_subscription",
    "add_user",
    "bot",
    "client",
    "owner",
    "panel",
    "test_container",
]

CHANNEL_ID = -100500
URL = "https://t.me/some_channel"


async def save_settings(session, **fields):
    earning = {"legacy_key": 1, "enabled": True, "audience": "all"} | fields
    columns = ("access", "requirements", "notifications", "referral", "menu", "backup")
    names = ", ".join((*columns, "blacklist", "extra"))
    empty = ", ".join(["'{}'"] * (len(columns) + 2))
    await session.execute(
        text(f"""
            INSERT INTO tobevpn.settings (id, default_currency, earning, {names})
            VALUES (1, 'RUB', CAST(:earning AS jsonb), {empty})
            ON CONFLICT (id) DO UPDATE SET earning = excluded.earning
        """),
        {"earning": json.dumps(earning)},
    )


async def insert_task(session, **fields):
    values = {
        "title": "Channel",
        "channel_id": CHANNEL_ID,
        "channel_url": URL,
        "days": 0,
        "reset_traffic": False,
        "discount": 0,
        "max_claims": None,
        "active": True,
        "deleted": False,
        "plan_id": None,
        "trial_plan_id": None,
        "trial_days": None,
    } | fields
    names = ", ".join(values)
    binds = ", ".join(f":{name}" for name in values)
    return await session.scalar(
        text(f"INSERT INTO tobevpn.channel_tasks ({names}) VALUES ({binds}) RETURNING id"), values
    )


async def claims(session):
    result = await session.execute(text("SELECT * FROM tobevpn.channel_claims ORDER BY id"))
    return [dict(row) for row in result.mappings()]


async def insert_old_claim(session, task_id, user_id, status="completed", **payload):
    """A row the way the old service wrote it."""
    return await session.scalar(
        text("""
            INSERT INTO tobevpn.channel_claims
                (task_id, user_id, payload, status, subscription_applied, reset_started,
                 reset_applied, completed_at)
            VALUES (:task, :user, CAST(:payload AS jsonb), CAST(:status AS text),
                    false, false, false,
                    CASE WHEN CAST(:status AS text) = 'completed' THEN now() END)
            RETURNING id
        """),
        {
            "task": task_id,
            "user": user_id,
            "status": status,
            "payload": json.dumps({"days": 3, "discount": 5, "reset_traffic": True} | payload),
        },
    )


@pytest.fixture
async def tasker(session, bot):
    await save_settings(session)


@pytest.fixture
def add_task(session, tasker):
    async def add(**fields):
        return await insert_task(session, **fields)

    return add


@pytest.fixture
def telegram(monkeypatch):
    return use_fake_bot(
        monkeypatch,
        FakeBotSession(
            {
                "getChatMember": {"status": "administrator"},
                "getChat": {
                    "id": CHANNEL_ID,
                    "type": "channel",
                    "title": "Some channel",
                    "username": "some_channel",
                },
            }
        ),
    )


@pytest.fixture
def claim(test_container, telegram):
    async def run(user, task_id):
        async with test_container() as request:
            use_case = await request.get(ClaimTaskRewardUseCase)
            return await use_case(user, ClaimTaskRewardDto(task_id=task_id))

    return run


@pytest.fixture
def resume(test_container, session, telegram):
    async def run(*, due=True):
        if due:
            await session.execute(
                text("""
                    UPDATE tobevpn.channel_claims
                       SET payload = jsonb_set(payload, '{run,next_attempt_at}',
                                               to_jsonb(now() - interval '1 hour'))
                     WHERE status = 'pending'
                       AND payload #>> '{run,next_attempt_at}' IS NOT NULL
                """)
            )
        async with test_container() as request:
            await (await request.get(ResumeTaskRewardsUseCase)).system()

    return run

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import GB_TO_BYTES
from app.core.enums import SubscriptionStatus
from app.core.utils.time import datetime_now
from app.modules.settings.dto import UpdateBotSettingsDto
from app.modules.settings.repository import SettingsRepository
from app.modules.subscriptions.dto import CreateSubscriptionDto
from app.modules.subscriptions.repository import SubscriptionRepository
from app.modules.tasker.dto import ClaimTaskRewardDto, TaskClaimOutcome
from app.modules.tasker.usecases import ClaimTaskRewardUseCase, ListAvailableTasksUseCase
from app.modules.users.dto import CreateUserDto, UpdateUserDto
from app.modules.users.repository import UserRepository
from tests.fakes.container import make_test_container
from tests.fakes.remnawave import _user_payload
from tests.fakes.telegram_bot import refusal
from tests.modules.subscriptions.factories import make_plan_snapshot
from tests.modules.tasker.conftest import claims, insert_old_claim, insert_task, save_settings
from tests.modules.tobevpn.test_promocode_activation import PANEL_ID, PanelProvider, events

DONE = TaskClaimOutcome.DONE
DELAYED = TaskClaimOutcome.DELAYED
PATCH = "PATCH /api/users"


def nearly(moment, expected):
    return abs(moment - expected) < timedelta(seconds=5)


async def test_days_reset_and_discount_come_once(
    session,
    claim,
    add_task,
    add_subscription,
    owner,
    panel,
    subscription_repository,
    user_repository,
):
    before = await add_subscription(used_gb=30)
    task_id = await add_task(days=7, reset_traffic=True, discount=20)

    assert await claim(owner, task_id) is DONE
    assert await claim(owner, task_id) is TaskClaimOutcome.ALREADY_CLAIMED

    after = await subscription_repository.get_by_id(before.id)
    assert nearly(after.expire_at, before.expire_at + timedelta(days=7))
    assert panel.user["userTraffic"]["usedTrafficBytes"] == 0
    assert panel.count("reset-traffic") == 1
    assert (await user_repository.find_by_id(owner.id)).purchase_discount == 20
    [row] = await claims(session)
    assert (row["status"], row["subscription_applied"], row["reset_applied"]) == (
        "completed",
        True,
        True,
    )
    [event] = await events(session, "ChannelTaskCompletedEvent")
    assert (event["days"], event["discount_before"], event["discount_after"]) == (7, 0, 20)
    assert event["traffic_before"] == 30 * GB_TO_BYTES
    assert event["expire_before"] < event["expire_after"]
    # the customer gets the bot's answer, not a letter about a renewal
    assert await events(session, "SubscriptionRenewedEvent") == []
    assert await events(session, "SubscriptionPurchasedEvent") == []


async def test_a_smaller_discount_leaves_the_larger_one(
    session, claim, add_task, owner, user_repository
):
    await user_repository.update_fields(owner.id, UpdateUserDto(purchase_discount=50))
    task_id = await add_task(discount=20)
    assert await claim(owner, task_id) is DONE
    assert (await user_repository.find_by_id(owner.id)).purchase_discount == 50
    [event] = await events(session, "ChannelTaskCompletedEvent")
    assert (event["discount"], event["discount_after"]) == (20, 50)


async def test_no_subscription_gets_one_on_the_tasks_plan(
    claim, add_task, add_plan, owner, subscription_repository, user_repository
):
    plan_id = await add_plan("Gift")
    task_id = await add_task(days=5, plan_id=plan_id)
    assert await claim(owner, task_id) is DONE
    [given] = await subscription_repository.get_live_by_user(owner.id)
    assert given.plan_snapshot.plan_id == plan_id
    assert (await user_repository.find_by_id(owner.id)).is_trial_available is False
    assert nearly(given.expire_at, datetime_now() + timedelta(days=5))


async def test_no_subscription_and_no_plan_is_refused(session, claim, add_task, owner):
    task_id = await add_task(days=5)
    assert await claim(owner, task_id) is TaskClaimOutcome.SUBSCRIPTION_REQUIRED
    assert await claims(session) == []


@pytest.mark.parametrize("replaces", [True, False])
async def test_a_trial_is_replaced_only_when_the_task_says_so(
    session,
    claim,
    add_task,
    add_plan,
    add_subscription,
    owner,
    subscription_repository,
    user_repository,
    replaces,
):
    trial_id = await add_plan("Trial", trial=True)
    plan_id = await add_plan("Regular")
    trial = await add_subscription(is_trial=True, days=2)
    await session.execute(
        text("""
            UPDATE public.subscriptions
               SET plan_snapshot = jsonb_set(plan_snapshot, '{plan_id}',
                                             to_jsonb(CAST(:plan AS int)))
        """),
        {"plan": trial_id},
    )
    session.expire_all()
    fields = {"trial_plan_id": plan_id, "trial_days": 9} if replaces else {}
    task_id = await add_task(days=4, **fields)

    assert await claim(owner, task_id) is DONE

    live = [
        item
        for item in await subscription_repository.get_live_by_user(owner.id)
        if item.status is not SubscriptionStatus.DELETED
    ]
    [after] = live
    [event] = await events(session, "ChannelTaskCompletedEvent")
    assert (await user_repository.find_by_id(owner.id)).is_trial_available is not replaces
    if replaces:
        assert (after.is_trial, after.plan_snapshot.plan_id) == (False, plan_id)
        assert nearly(after.expire_at, datetime_now() + timedelta(days=9))
        assert event["previous_plan_snapshot"] is not None
    else:
        assert (after.is_trial, after.plan_snapshot.plan_id) == (True, trial_id)
        assert nearly(after.expire_at, trial.expire_at + timedelta(days=4))
        assert event["previous_plan_snapshot"] is None


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        ({"status": "left"}, TaskClaimOutcome.NOT_SUBSCRIBED),
        ({"status": "kicked"}, TaskClaimOutcome.NOT_SUBSCRIBED),
        (refusal(400, "chat not found"), TaskClaimOutcome.CHECK_FAILED),
        (OSError("silent"), TaskClaimOutcome.CHECK_FAILED),
    ],
)
async def test_nothing_is_given_without_a_proven_membership(
    session, claim, add_task, add_subscription, owner, telegram, panel, reply, outcome
):
    await add_subscription()
    task_id = await add_task(days=7)
    telegram.replies["getChatMember"] = reply
    assert await claim(owner, task_id) is outcome
    assert await claims(session) == []
    assert panel.count(PATCH) == 0


async def test_refusals_leave_no_place_taken(session, claim, add_task, add_user, owner):
    full = await add_task(discount=5, max_claims=1)
    await insert_old_claim(session, full, (await add_user(777, "first")).id)
    off = await add_task(discount=5, active=False)
    deleted = await add_task(discount=5, deleted=True)
    assert await claim(owner, full) is TaskClaimOutcome.FULL
    assert await claim(owner, off) is TaskClaimOutcome.UNAVAILABLE
    assert await claim(owner, deleted) is TaskClaimOutcome.UNAVAILABLE
    assert await claim(owner, 10**6) is TaskClaimOutcome.UNAVAILABLE
    await save_settings(session, enabled=False)
    assert await claim(owner, await add_task(discount=5)) is TaskClaimOutcome.UNAVAILABLE
    assert len(await claims(session)) == 1


@pytest.mark.parametrize("was_done", [False, True])
async def test_a_silent_panel_delays_the_days_and_never_doubles_them(
    session,
    claim,
    resume,
    add_task,
    add_subscription,
    owner,
    panel,
    subscription_repository,
    was_done,
):
    before = await add_subscription()
    task_id = await add_task(days=7, discount=10)
    panel.broken = (PATCH, was_done)
    assert await claim(owner, task_id) is DELAYED
    [row] = await claims(session)
    assert row["status"] == "pending"
    assert row["payload"]["run"]["last_error"]
    assert "silent" not in row["payload"]["run"]["last_error"]
    assert await events(session, "ChannelTaskCompletedEvent") == []

    # switching the task off or editing it doesn't touch what is promised
    await session.execute(
        text("UPDATE tobevpn.channel_tasks SET active = false, deleted = true, days = 300")
    )
    panel.broken = None
    await resume(due=False)
    assert (await claims(session))[0]["status"] == "pending"
    await resume()
    await resume()

    after = await subscription_repository.get_by_id(before.id)
    assert nearly(after.expire_at, before.expire_at + timedelta(days=7))
    assert (await claims(session))[0]["status"] == "completed"
    assert len(await events(session, "ChannelTaskCompletedEvent")) == 1


async def test_a_failed_reset_is_repeated_without_the_days(
    session, claim, add_task, add_subscription, owner, panel, subscription_repository
):
    before = await add_subscription(used_gb=50)
    task_id = await add_task(days=7, reset_traffic=True)
    panel.broken = ("reset-traffic", False)
    assert await claim(owner, task_id) is DELAYED
    [row] = await claims(session)
    assert (row["subscription_applied"], row["reset_applied"]) == (True, False)

    # the customer presses again before the worker gets to it
    panel.broken = None
    assert await claim(owner, task_id) is DONE
    after = await subscription_repository.get_by_id(before.id)
    assert nearly(after.expire_at, before.expire_at + timedelta(days=7))
    assert panel.user["userTraffic"]["usedTrafficBytes"] == 0


async def test_an_unfinished_reward_blocks_other_tasks_and_a_running_one_isnt_doubled(
    session, claim, add_task, add_subscription, owner, panel, test_container
):
    await add_subscription()
    first, second = await add_task(days=7), await add_task(discount=5)
    panel.broken = (PATCH, False)
    assert await claim(owner, first) is DELAYED
    assert await claim(owner, second) is TaskClaimOutcome.FINISH_PENDING
    async with test_container() as request:
        shown = await (await request.get(ListAvailableTasksUseCase))(owner)
    assert [task.id for task in shown.tasks] == [first, second]

    # as if another process held the row
    await session.execute(
        text("""
            UPDATE tobevpn.channel_claims SET payload = jsonb_set(payload, '{run}',
                payload -> 'run' || jsonb_build_object('last_error', NULL,
                                                       'next_attempt_at', now() + interval '1 min'))
        """)
    )
    calls = len(panel.calls)
    assert await claim(owner, first) is DELAYED
    assert len(panel.calls) == calls


async def test_a_plan_gone_before_anything_is_given_frees_the_place(
    session, claim, add_task, add_plan, owner
):
    plan_id = await add_plan("Trial only", trial=True)
    task_id = await add_task(days=5, plan_id=plan_id)
    assert await claim(owner, task_id) is TaskClaimOutcome.PLAN_UNAVAILABLE
    assert await claims(session) == []


async def test_a_reservation_of_the_old_service_waits_for_an_admin(
    session, claim, resume, add_task, owner
):
    task_id = await add_task(discount=5)
    await insert_old_claim(session, task_id, owner.id, status="pending")
    assert await claim(owner, task_id) is TaskClaimOutcome.REVIEW_REQUIRED
    await resume()
    assert (await claims(session))[0]["status"] == "pending"


async def test_an_unlimited_subscription_gets_the_rest_of_the_reward(
    claim, add_task, add_subscription, owner, user_repository, subscription_repository
):
    before = await add_subscription(days=80 * 365)
    task_id = await add_task(days=7, discount=15)
    assert await claim(owner, task_id) is DONE
    assert (await subscription_repository.get_by_id(before.id)).expire_at == before.expire_at
    assert (await user_repository.find_by_id(owner.id)).purchase_discount == 15


@pytest.mark.parametrize("rival", ["same_customer", "last_place"])
async def test_parallel_checks_give_one_reward(engine, config, panel, telegram, rival):
    """Real transactions on separate connections, so everything is removed by hand."""
    sessions = [AsyncSession(engine, expire_on_commit=False) for _ in range(3)]
    setup = sessions[0]
    await save_settings(setup)
    await SettingsRepository(setup).update_bot_settings(UpdateBotSettingsDto(token="1:secret"))
    repository = UserRepository(setup)
    users = [
        await repository.create(CreateUserDto(name=f"race{n}", telegram_id=987100 + n))
        for n in range(2)
    ]
    panel.store[PANEL_ID] = _user_payload(
        user_id=PANEL_ID, username="race", expire_at=datetime_now() + timedelta(days=10)
    )
    before = await SubscriptionRepository(setup).create(
        CreateSubscriptionDto(
            user_id=users[0].id,
            remnawave_user_id=PANEL_ID,
            status=SubscriptionStatus.ACTIVE,
            expire_at=datetime_now() + timedelta(days=10),
            url="https://panel.example/race",
            plan_snapshot=make_plan_snapshot(),
            traffic_limit=100,
            device_limit=3,
        )
    )
    same = rival == "same_customer"
    task_id = await insert_task(
        setup, days=7 if same else 0, discount=10, max_claims=None if same else 1
    )
    await setup.commit()
    containers = [make_test_container(s, config, PanelProvider(panel)) for s in sessions[1:]]

    async def press(container, user):
        async with container() as request:
            use_case = await request.get(ClaimTaskRewardUseCase)
            return await use_case(user, ClaimTaskRewardDto(task_id=task_id))

    try:
        results = await asyncio.gather(
            press(containers[0], users[0]), press(containers[1], users[0 if same else 1])
        )
        assert results.count(DONE) == 1, results
        refused = next(result for result in results if result is not DONE)
        assert refused in (
            {TaskClaimOutcome.ALREADY_CLAIMED, DELAYED} if same else {TaskClaimOutcome.FULL}
        )
        await setup.rollback()
        setup.expire_all()
        assert len(await claims(setup)) == 1
        after = await SubscriptionRepository(setup).get_by_id(before.id)
        assert nearly(after.expire_at, before.expire_at + timedelta(days=7 if same else 0))
    finally:
        for container in containers:
            await container.close()
        for item in sessions:
            await item.rollback()
        for table in (
            "public.event_outbox",
            "public.subscription_purchase_idempotency",
            "tobevpn.channel_claims",
            "tobevpn.channel_tasks",
            "tobevpn.settings",
            "public.subscriptions",
            "public.users",
            "public.bot_settings",
        ):
            await setup.execute(text(f"DELETE FROM {table}"))
        await setup.commit()
        for item in sessions:
            await item.close()

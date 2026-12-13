from types import SimpleNamespace
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest
from aiogram.enums import ChatMemberStatus
from pydantic import SecretStr
from remnapy.exceptions import ApiErrorResponse, NotFoundError

from src.application.dto import UserDto
from src.application.use_cases.access.queries.requirements import (
    ChannelRefusals,
    CheckChannelSubscription,
)
from src.application.use_cases.remnawave.commands.synchronization import SyncAllUsersFromBot
from src.infrastructure.services.bot import BotService


async def test_inline_check_and_bot_states_share_one_telegram_request():
    bot = SimpleNamespace(
        get_me=AsyncMock(
            return_value=SimpleNamespace(
                username="shop_bot",
                can_join_groups=True,
                can_read_all_group_messages=False,
                supports_inline_queries=True,
            )
        )
    )
    service = BotService(bot, SimpleNamespace())
    assert await service.is_inline_enabled()
    assert await service.get_bot_states() == {
        "groups_mode": "Enabled",
        "privacy_mode": "Enabled",
        "inline_mode": "Enabled",
    }
    bot.get_me.assert_awaited_once()


async def test_channel_confirmation_bypasses_cached_refusal_and_never_caches_access():
    req = SimpleNamespace(
        channel_required=True,
        channel_link=SecretStr("@test_channel"),
        channel_url="https://t.me/test_channel",
        channel_has_username=True,
    )
    left = SimpleNamespace(status=ChatMemberStatus.LEFT)
    joined = SimpleNamespace(status=ChatMemberStatus.MEMBER)
    bot = SimpleNamespace(get_chat_member=AsyncMock(side_effect=[left, joined, left]))
    check = CheckChannelSubscription(
        SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(requirements=req))),
        bot,
        SimpleNamespace(),
        ChannelRefusals(),
    )
    user = UserDto(id=1, telegram_id=42, name="Customer")

    assert not (await check(user)).is_subscribed
    assert not (await check(user)).is_subscribed
    bot.get_chat_member.assert_awaited_once_with("@test_channel", 42)
    assert (await check(user, True)).is_subscribed
    assert not (await check(user)).is_subscribed
    assert bot.get_chat_member.await_count == 3


@pytest.mark.parametrize("gone", [False, True])
async def test_panel_sync_reads_only_when_patch_reports_a_missing_user(gone):
    first, second = [UserDto(id=i, telegram_id=i + 100, name="Customer") for i in (1, 2)]
    ref = uuid4()
    subscription = SimpleNamespace(
        url="https://example.test/old", user_remna_id=ref, grace_until=None
    )
    patched = SimpleNamespace(subscription_url=subscription.url)
    remna = SimpleNamespace(
        update_user_subscription=AsyncMock(
            side_effect=[patched, NotFoundError(404, ApiErrorResponse(message="Not found"))]
        ),
        get_user_by_uuid=AsyncMock(return_value=None if gone else patched),
        create_user=AsyncMock(return_value=patched),
    )
    users = SimpleNamespace(
        get_max_id=AsyncMock(return_value=second.id),
        get_all=AsyncMock(return_value=[first, second]),
    )
    sync_remna_user = SimpleNamespace(system=AsyncMock())
    sync = SyncAllUsersFromBot(
        SimpleNamespace(),
        users,
        SimpleNamespace(get_current=AsyncMock(return_value=subscription)),
        remna,
        sync_remna_user,
    )
    result = await sync.system()
    assert result["total_bot_users"] == 2
    assert result["updated"] == 1
    assert result["recreated"] == int(gone)
    assert result["errors"] == int(not gone)
    assert remna.update_user_subscription.await_count == 2
    remna.get_user_by_uuid.assert_awaited_once_with(ref)
    assert remna.create_user.await_count == int(gone)
    assert sync_remna_user.system.await_count == int(gone)


async def test_reverse_sync_pages_by_id_and_leaves_new_users_for_the_next_run():
    first_page = [UserDto(id=i, name="Customer") for i in range(1, 501)]
    last = UserDto(id=503, name="Customer")
    created_later = UserDto(id=504, name="New customer")
    users = SimpleNamespace(
        get_max_id=AsyncMock(return_value=last.id),
        get_all=AsyncMock(side_effect=[first_page, [last, created_later]]),
    )
    sync = SyncAllUsersFromBot(
        SimpleNamespace(), users, SimpleNamespace(), SimpleNamespace(), SimpleNamespace()
    )
    result = [user.id async for user in sync._iter_bot_users()]
    assert result == [user.id for user in first_page] + [503]
    assert users.get_all.await_args_list == [
        call(limit=500, after_id=None),
        call(limit=500, after_id=500),
    ]

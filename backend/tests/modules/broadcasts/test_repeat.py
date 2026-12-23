import json
from pathlib import Path
from typing import Any, Optional

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.db.models.broadcast import BroadcastRecipient
from app.core.db.uow import UnitOfWork
from app.core.enums import (
    BroadcastChannel,
    BroadcastDelivery,
    BroadcastMediaType,
    BroadcastRecipientStatus,
    BroadcastStatus,
    Role,
)
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError
from app.core.ports import EventPublisher
from app.core.utils.time import datetime_now
from app.modules.broadcasts.copying import BroadcastCopier
from app.modules.broadcasts.dto import (
    BroadcastAppAudience,
    BroadcastAudienceDto,
    BroadcastDto,
)
from app.modules.broadcasts.recipient_repository import BroadcastRecipientRepository
from app.modules.broadcasts.render import outgoing_media
from app.modules.broadcasts.repository import BroadcastRepository
from app.modules.broadcasts.usecases import DuplicateBroadcastUseCase, RepeatBroadcastUseCase
from app.modules.broadcasts.validation import assert_references
from app.modules.promocodes import PromocodeRepository
from app.modules.users.dto import CreateUserDto, UserDto
from app.modules.users.repository import UserRepository
from tests.modules.broadcasts.factories import make_customer, set_broadcast
from tests.modules.broadcasts.test_usecases import _make

SENT = BroadcastRecipientStatus.SENT
FAILED = BroadcastRecipientStatus.FAILED
FILE_ID = "old-bot-photo"


@pytest.fixture
async def admin(user_repository: UserRepository) -> UserDto:
    return await user_repository.create(
        CreateUserDto(name="admin", role=Role.ADMIN, login="repeat-admin")
    )


@pytest.fixture
def copier(
    broadcast_repository: BroadcastRepository,
    config: AppConfig,
    tmp_path: Path,
    uow: UnitOfWork,
    event_publisher: EventPublisher,
) -> BroadcastCopier:
    media_config = config.model_copy(update={"media_dir": tmp_path})
    return BroadcastCopier(broadcast_repository, media_config, uow, event_publisher)


@pytest.fixture
def repeat(
    broadcast_repository: BroadcastRepository, copier: BroadcastCopier
) -> RepeatBroadcastUseCase:
    return RepeatBroadcastUseCase(broadcast_repository, copier)


@pytest.fixture
def recipients(session: AsyncSession) -> BroadcastRecipientRepository:
    return BroadcastRecipientRepository(session)


async def _customers(users: UserRepository, session: AsyncSession, first: int, n: int) -> list[int]:
    return [await make_customer(users, session, telegram_id=first + i) for i in range(n)]


async def _sent(
    session: AsyncSession,
    broadcast: BroadcastDto,
    outcomes: dict[int, BroadcastRecipientStatus],
) -> None:
    session.add_all(
        BroadcastRecipient(broadcast_id=broadcast.id, user_id=user_id, status=status)
        for user_id, status in outcomes.items()
    )
    await session.flush()
    await set_broadcast(
        session,
        broadcast.id,
        status=BroadcastStatus.COMPLETED,
        sent_count=sum(status is SENT for status in outcomes.values()),
        completed_at=datetime_now(),
    )


async def _materialized(
    session: AsyncSession, recipients: BroadcastRecipientRepository, draft: BroadcastDto
) -> set[int]:
    await recipients.materialize(
        draft.id,
        draft.audience,
        draft.category,
        draft.delivery,
        draft.email_fallback,
        datetime_now(),
    )
    preview = await recipients.count_audience(
        draft.audience, draft.category, draft.delivery, draft.email_fallback, datetime_now()
    )
    rows = await session.scalars(
        select(BroadcastRecipient.user_id).where(BroadcastRecipient.broadcast_id == draft.id)
    )
    found = set(rows)
    assert preview.total == len(found)
    return found


async def test_a_repeat_reaches_only_those_without_the_message(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
    admin: UserDto,
) -> None:
    got, failed, recalled, blocked, newcomer = await _customers(user_repository, session, 7100, 5)
    source = await _make(broadcast_repository, post_to_channel=True, title="Tasks")
    await _sent(
        session,
        source,
        {
            got: SENT,
            failed: FAILED,
            recalled: BroadcastRecipientStatus.RECALLED,
            blocked: BroadcastRecipientStatus.BLOCKED,
        },
    )

    draft = await repeat(admin, source.id)

    assert draft.status is BroadcastStatus.DRAFT
    assert (draft.title, draft.contents) == ("Tasks", source.contents)
    assert draft.audience.exclude_broadcast_id == source.id
    # the channel has the post already
    assert not draft.post_to_channel
    assert await _materialized(session, recipients, draft) == {failed, blocked, newcomer}


async def test_a_repeat_of_a_repeat_excludes_both(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
    admin: UserDto,
) -> None:
    first, second, third = await _customers(user_repository, session, 7200, 3)
    source = await _make(broadcast_repository)
    await _sent(session, source, {first: SENT, second: FAILED})
    again = await repeat(admin, source.id)
    await _sent(session, again, {second: SENT, third: FAILED})

    from_repeat = await repeat(admin, again.id)
    from_source = await repeat(admin, source.id)

    assert from_repeat.audience.exclude_broadcast_id == source.id
    assert await _materialized(session, recipients, from_repeat) == {third}
    assert await _materialized(session, recipients, from_source) == {third}


async def test_picked_customers_are_excluded_too(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
    admin: UserDto,
) -> None:
    got, failed, _ = await _customers(user_repository, session, 7300, 3)
    source = await _make(
        broadcast_repository, audience=BroadcastAudienceDto(user_ids=[got, failed])
    )
    await _sent(session, source, {got: SENT, failed: FAILED})

    draft = await repeat(admin, source.id)

    assert await _materialized(session, recipients, draft) == {failed}


async def test_retrying_failures_skips_whom_a_repeat_reached(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
    admin: UserDto,
) -> None:
    reached, still_failed = await _customers(user_repository, session, 7400, 2)
    source = await _make(broadcast_repository)
    await _sent(session, source, {reached: FAILED, still_failed: FAILED})
    again = await repeat(admin, source.id)
    await _sent(session, again, {reached: SENT, still_failed: FAILED})

    assert await recipients.reset_failed(source.id, source.campaign_id) == 1
    assert await recipients.reset_failed(again.id, again.campaign_id) == 1


async def test_a_failed_channel_is_retried_though_the_other_delivered(
    session: AsyncSession,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
) -> None:
    [customer] = await _customers(user_repository, session, 7450, 1)
    source = await _make(broadcast_repository)
    await _sent(session, source, {customer: SENT})
    session.add(
        BroadcastRecipient(
            broadcast_id=source.id,
            user_id=customer,
            channel=BroadcastChannel.EMAIL,
            status=FAILED,
        )
    )
    await session.flush()

    assert await recipients.reset_failed(source.id, source.campaign_id) == 1


@pytest.mark.parametrize(
    "status", [BroadcastStatus.DRAFT, BroadcastStatus.SCHEDULED, BroadcastStatus.SENDING]
)
async def test_an_unfinished_broadcast_is_not_repeated(
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    admin: UserDto,
    status: BroadcastStatus,
) -> None:
    source = await _make(broadcast_repository, status)
    with pytest.raises(ConflictError) as caught:
        await repeat(admin, source.id)
    assert caught.value.code is ErrorCode.BROADCAST_INVALID_STATUS


async def test_an_announcement_to_installations_is_not_repeated(
    repeat: RepeatBroadcastUseCase, broadcast_repository: BroadcastRepository, admin: UserDto
) -> None:
    source = await _make(
        broadcast_repository,
        BroadcastStatus.COMPLETED,
        delivery=BroadcastDelivery.APP,
        audience=BroadcastAudienceDto(app_audience=BroadcastAppAudience.EVERYONE),
    )
    with pytest.raises(ConflictError):
        await repeat(admin, source.id)


async def test_a_pruned_list_of_recipients_refuses_the_repeat_and_its_draft(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    promocode_repository: PromocodeRepository,
    user_repository: UserRepository,
    admin: UserDto,
) -> None:
    [customer] = await _customers(user_repository, session, 7500, 1)
    source = await _make(broadcast_repository)
    await _sent(session, source, {customer: SENT})
    draft = await repeat(admin, source.id)
    await assert_references(draft, broadcast_repository, promocode_repository)
    await session.execute(text("DELETE FROM broadcast_recipients"))

    for attempt in (
        assert_references(draft, broadcast_repository, promocode_repository),
        # last: its refusal rolls the test's transaction back
        repeat(admin, source.id),
    ):
        with pytest.raises(ConflictError) as caught:
            await attempt
        assert caught.value.code is ErrorCode.BROADCAST_RECIPIENTS_PRUNED


async def _import(
    session: AsyncSession, broadcasts: dict[int, dict[str, Any]], receipts: dict[str, list[int]]
) -> None:
    await session.execute(text("CREATE SCHEMA IF NOT EXISTS fork_import"))
    await session.execute(
        text("CREATE TABLE fork_import.source_rows (kind text, key text, data jsonb)")
    )
    await session.execute(
        text(
            "CREATE TABLE fork_import.id_map"
            " (source_table text, source_id int, target_table text, target_id int)"
        )
    )
    rows = [("broadcasts", str(key), data) for key, data in broadcasts.items()]
    rows += [
        ("broadcast_deliveries", f"{campaign}{i}", {"campaign_id": campaign, "telegram_id": i})
        for campaign, telegram_ids in receipts.items()
        for i in telegram_ids
    ]
    for kind, key, data in rows:
        await session.execute(
            text("INSERT INTO fork_import.source_rows VALUES (:kind,:key,cast(:data AS jsonb))"),
            {"kind": kind, "key": key, "data": json.dumps(data)},
        )
    for key in broadcasts:
        await session.execute(
            text("INSERT INTO fork_import.id_map VALUES ('broadcasts',:id,'broadcasts',:id)"),
            {"id": key},
        )


def _old(campaign: str, audience: str = "ALL", media: Optional[str] = FILE_ID) -> dict[str, Any]:
    return {
        "status": "COMPLETED",
        "audience": audience,
        "campaign_id": campaign,
        "excluded_telegram_ids": [],
        "exclude_registered_older_than_days": None,
        "payload": {
            "media_type": "PHOTO" if media else None,
            "media": {"kind": "file_id", "value": media} if media else None,
        },
    }


async def test_a_broadcast_of_the_old_bot_is_repeated_by_its_receipts(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    copier: BroadcastCopier,
    broadcast_repository: BroadcastRepository,
    recipients: BroadcastRecipientRepository,
    user_repository: UserRepository,
    admin: UserDto,
    tmp_path: Path,
) -> None:
    # the second got a repeat deleted since
    got, _, failed, newcomer = await _customers(user_repository, session, 7600, 4)
    without_telegram = await make_customer(
        user_repository, session, telegram_id=None, email="old@example.com"
    )
    first = await _make(broadcast_repository, audience=BroadcastAudienceDto(user_ids=[got]))
    second = await _make(broadcast_repository, audience=BroadcastAudienceDto(user_ids=[failed]))
    await _sent(session, first, {got: SENT})
    await _sent(session, second, {failed: FAILED})
    await _import(session, {first.id: _old("a"), second.id: _old("a")}, {"a": [7600, 7601]})
    # the import's messages may be pruned, its receipts stay
    await session.execute(text("DELETE FROM broadcast_recipients"))

    draft = await repeat(admin, second.id)

    # repeats of any broadcast of the campaign know of each other
    assert draft.audience == BroadcastAudienceDto(exclude_broadcast_id=first.id)
    assert (draft.media_type, draft.media_file_id) == (BroadcastMediaType.PHOTO, FILE_ID)
    media = outgoing_media(tmp_path, draft)
    assert media is not None and (media.file_id, media.path) == (FILE_ID, None)
    draft = draft.model_copy(update={"email_fallback": True})
    assert await _materialized(session, recipients, draft) == {failed, newcomer, without_telegram}

    await _sent(session, draft, {})
    copy = await DuplicateBroadcastUseCase(broadcast_repository, copier)(admin, draft.id)
    assert copy.media_file_id == FILE_ID


@pytest.mark.parametrize(
    "changes",
    [
        {"audience": "PLAN"},
        {"channel": "EMAIL"},
        {"excluded_telegram_ids": [5]},
        {"exclude_registered_older_than_days": 7},
        {"payload": {"media_type": "PHOTO", "media": {"kind": "fs", "value": "/x.png"}}},
    ],
)
async def test_what_the_import_cannot_restore_is_refused(
    session: AsyncSession,
    repeat: RepeatBroadcastUseCase,
    broadcast_repository: BroadcastRepository,
    admin: UserDto,
    changes: dict[str, Any],
) -> None:
    source = await _make(broadcast_repository, BroadcastStatus.COMPLETED)
    await _import(session, {source.id: _old("a") | changes}, {})
    with pytest.raises(ConflictError) as caught:
        await repeat(admin, source.id)
    assert caught.value.code is ErrorCode.BROADCAST_IMPORTED_REVIEW

from typing import Any, Optional

import pytest

from app.core.actor import SYSTEM_ACTOR, Actor
from app.core.db.uow import UnitOfWork
from app.core.enums import Locale
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, ValidationError
from app.modules.notifications.chat_lookup import parse_chat_reference
from app.modules.notifications.dto import (
    NotificationChatDto,
    NotificationGroup,
    SaveNotificationChatDto,
)
from app.modules.notifications.events import NotificationSettingsChangedEvent
from app.modules.notifications.render import NotificationRenderer
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.usecases import (
    DeleteNotificationChatUseCase,
    ListNotificationChatsUseCase,
    SaveNotificationChatUseCase,
    SendTestToChatUseCase,
)
from tests.fakes.events import RecordingEventPublisher
from tests.fakes.telegram_bot import FakeBotSession, refusal, use_fake_bot

_CHAT_ID = -1001234567890
_MONEY = NotificationGroup.MONEY


@pytest.fixture
def admin_actor() -> Actor:
    return SYSTEM_ACTOR


class _Token:
    def __init__(self, token: Optional[str] = "123:abc") -> None:
        self._token = token

    async def get_bot_token(self) -> tuple[Optional[str], Optional[str]]:
        return self._token, None


class _Renderer:
    async def build(self) -> NotificationRenderer:
        text = "ntf-test = Push works\n    .title = Test notification\n"
        return NotificationRenderer({Locale.EN: text}, default_locale=Locale.EN)


def _bot(
    monkeypatch: pytest.MonkeyPatch,
    *,
    chat: Optional[dict[str, Any]] = None,
    member: Optional[dict[str, Any]] = None,
    sent: object = None,
) -> FakeBotSession:
    return use_fake_bot(
        monkeypatch,
        FakeBotSession(
            {
                "getChat": {"id": _CHAT_ID, "title": "Team", "type": "supergroup", **(chat or {})},
                "getChatMember": member or {"status": "member"},
                "sendMessage": sent or {"message_id": 1},
            }
        ),
    )


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("-1001234567890", (_CHAT_ID, None)),
        (" @team_chat ", ("@team_chat", None)),
        ("team_chat", ("@team_chat", None)),
        ("https://t.me/team_chat/45", ("@team_chat", 45)),
        ("https://t.me/c/1234567890/45", (_CHAT_ID, 45)),
        ("t.me/c/1234567890/45/678?single", (_CHAT_ID, 45)),
    ],
)
def test_a_chat_is_named_by_id_username_or_link(
    reference: str, expected: tuple[object, Optional[int]]
) -> None:
    assert parse_chat_reference(reference) == expected


@pytest.mark.parametrize("reference", ["https://t.me/+AbCdEf", "", "two words", "t.me/c/x/1"])
def test_an_unusable_reference_is_refused(reference: str) -> None:
    with pytest.raises(ValidationError) as error:
        parse_chat_reference(reference)
    assert error.value.code is ErrorCode.NOTIFICATION_CHAT_INVALID


def _save(
    repository: NotificationRepository,
    uow: UnitOfWork,
    events: Optional[RecordingEventPublisher] = None,
    token: Optional[str] = "123:abc",
) -> SaveNotificationChatUseCase:
    return SaveNotificationChatUseCase(
        repository,
        _Token(token),  # type: ignore[arg-type]
        uow,
        events or RecordingEventPublisher(),
    )


async def test_a_topic_link_is_saved_with_the_chats_title(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
) -> None:
    session = _bot(monkeypatch, chat={"is_forum": True})
    events = RecordingEventPublisher()

    saved = await _save(notification_repository, uow, events)(
        admin_actor,
        SaveNotificationChatDto(
            group=_MONEY,
            chat="https://t.me/c/1234567890/45",
            disabled_event_types=["SubscriptionRenewedEvent"],
        ),
    )

    assert saved == NotificationChatDto(
        group=_MONEY,
        chat_id=_CHAT_ID,
        chat_title="Team",
        topic_id=45,
        disabled_event_types=["SubscriptionRenewedEvent"],
    )
    assert session.called("getChat") == [{"chat_id": _CHAT_ID}]
    [event] = events.events
    assert isinstance(event, NotificationSettingsChangedEvent)
    assert event.changed_fields == ["chat_money"]
    listed = await ListNotificationChatsUseCase(notification_repository, uow)(admin_actor)
    assert listed == [saved]


async def test_the_number_of_a_message_link_is_not_a_topic(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
) -> None:
    _bot(monkeypatch)
    saved = await _save(notification_repository, uow)(
        admin_actor, SaveNotificationChatDto(group=_MONEY, chat="https://t.me/c/1234567890/45")
    )
    assert saved.topic_id is None


async def test_the_general_topic_is_the_chat_itself(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
) -> None:
    _bot(monkeypatch, chat={"is_forum": True})
    saved = await _save(notification_repository, uow)(
        admin_actor, SaveNotificationChatDto(group=_MONEY, chat=str(_CHAT_ID), topic_id=1)
    )
    assert saved.topic_id is None


async def test_types_and_mode_are_edited_without_asking_telegram(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
) -> None:
    session = _bot(monkeypatch)
    save = _save(notification_repository, uow)
    await save(admin_actor, SaveNotificationChatDto(group=_MONEY, chat=str(_CHAT_ID)))
    session.calls.clear()

    saved = await save(
        admin_actor,
        SaveNotificationChatDto(group=_MONEY, chat=str(_CHAT_ID), also_personal=True),
    )

    assert (saved.chat_title, saved.also_personal) == ("Team", True)
    assert session.calls == []


@pytest.mark.parametrize(
    ("chat", "member", "topic_id", "code"),
    [
        ({"type": "private"}, {}, None, ErrorCode.NOTIFICATION_CHAT_INVALID),
        ({}, {"status": "left"}, None, ErrorCode.NOTIFICATION_CHAT_NOT_ACCESSIBLE),
        (
            {"type": "channel"},
            {"status": "administrator", "can_post_messages": False},
            None,
            ErrorCode.NOTIFICATION_CHAT_NOT_ACCESSIBLE,
        ),
        (
            {},
            {"status": "restricted", "can_send_messages": False},
            None,
            ErrorCode.NOTIFICATION_CHAT_NOT_ACCESSIBLE,
        ),
        ({}, {"status": "member"}, 45, ErrorCode.NOTIFICATION_CHAT_TOPIC_INVALID),
    ],
)
async def test_a_chat_the_bot_cannot_post_to_is_not_saved(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
    chat: dict[str, Any],
    member: dict[str, Any],
    topic_id: Optional[int],
    code: ErrorCode,
) -> None:
    _bot(monkeypatch, chat=chat, member=member)
    with pytest.raises(ValidationError) as error:
        await _save(notification_repository, uow)(
            admin_actor,
            SaveNotificationChatDto(group=_MONEY, chat=str(_CHAT_ID), topic_id=topic_id),
        )
    assert error.value.code is code
    assert await notification_repository.find_chat(_MONEY) is None


async def test_a_type_of_another_group_and_a_missing_token_are_refused(
    notification_repository: NotificationRepository, uow: UnitOfWork, admin_actor: Actor
) -> None:
    with pytest.raises(ValidationError) as foreign:
        await _save(notification_repository, uow)(
            admin_actor,
            SaveNotificationChatDto(
                group=_MONEY, chat=str(_CHAT_ID), disabled_event_types=["LoginFailedEvent"]
            ),
        )
    assert foreign.value.code is ErrorCode.NOTIFICATION_CHANNELS_INVALID
    with pytest.raises(ValidationError) as no_bot:
        await _save(notification_repository, uow, token=None)(
            admin_actor, SaveNotificationChatDto(group=_MONEY, chat=str(_CHAT_ID))
        )
    assert no_bot.value.code is ErrorCode.NOTIFICATION_CHAT_BOT_NOT_CONFIGURED


async def test_deleting_a_chat(
    notification_repository: NotificationRepository, uow: UnitOfWork, admin_actor: Actor
) -> None:
    async with uow:
        await notification_repository.save_chat(
            NotificationChatDto(group=_MONEY, chat_id=_CHAT_ID, chat_title="Team")
        )
    delete = DeleteNotificationChatUseCase(notification_repository, uow, RecordingEventPublisher())

    await delete(admin_actor, _MONEY)

    assert await notification_repository.list_chats() == []
    with pytest.raises(NotFoundError):
        await delete(admin_actor, _MONEY)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (None, None),
        (
            refusal(400, "Bad Request: message thread not found"),
            ErrorCode.NOTIFICATION_CHAT_TOPIC_INVALID,
        ),
        (
            refusal(403, "Forbidden: bot was kicked from the supergroup chat"),
            ErrorCode.NOTIFICATION_CHAT_NOT_ACCESSIBLE,
        ),
        (TimeoutError(), ErrorCode.NOTIFICATION_CHAT_TELEGRAM_UNAVAILABLE),
    ],
)
async def test_the_test_message_goes_to_the_topic_or_says_why_not(
    monkeypatch: pytest.MonkeyPatch,
    notification_repository: NotificationRepository,
    uow: UnitOfWork,
    admin_actor: Actor,
    answer: Optional[Exception],
    code: Optional[ErrorCode],
) -> None:
    async with uow:
        await notification_repository.save_chat(
            NotificationChatDto(group=_MONEY, chat_id=_CHAT_ID, chat_title="Team", topic_id=45)
        )
    session = _bot(monkeypatch, sent=answer)
    send = SendTestToChatUseCase(
        notification_repository,
        uow,
        _Token(),  # type: ignore[arg-type]
        _Renderer(),  # type: ignore[arg-type]
    )

    if code is None:
        await send(admin_actor, _MONEY)
    else:
        with pytest.raises(ValidationError) as error:
            await send(admin_actor, _MONEY)
        assert error.value.code is code

    [message] = session.called("sendMessage")
    assert (message["chat_id"], message["message_thread_id"]) == (_CHAT_ID, 45)
    assert "Test notification" in message["text"]


async def test_testing_a_group_without_a_chat_is_not_found(
    notification_repository: NotificationRepository, uow: UnitOfWork, admin_actor: Actor
) -> None:
    send = SendTestToChatUseCase(
        notification_repository,
        uow,
        _Token(),  # type: ignore[arg-type]
        _Renderer(),  # type: ignore[arg-type]
    )
    with pytest.raises(NotFoundError):
        await send(admin_actor, _MONEY)

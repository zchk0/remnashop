from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from remnapy.enums import TrafficLimitStrategy

from src.application.events.user import (
    SubscriptionExpiredAgoEvent,
    SubscriptionExpiresEvent,
    SubscriptionLimitedEvent,
)
from src.application.services.remnawave import RemnaWebhookService
from src.core.enums import UserNotificationType
from src.core.utils.remnawave import extract_expiration_hours


def _service() -> tuple[RemnaWebhookService, AsyncMock]:
    user = SimpleNamespace(id=1)
    expire_at = datetime(2026, 8, 10, tzinfo=UTC)
    subscription = SimpleNamespace(expire_at=expire_at, is_trial=False)
    event_bus = AsyncMock()

    service = RemnaWebhookService.__new__(RemnaWebhookService)
    service.user_dao = SimpleNamespace(get_by_remna_uuid=AsyncMock(return_value=user))
    service.subscription_dao = SimpleNamespace(get_current=AsyncMock(return_value=subscription))
    service.event_bus = event_bus

    return service, event_bus.publish


async def test_remnawave_limit_event_uses_panel_reset_date(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.core.utils.time.datetime_now", lambda: datetime(2026, 10, 7, 12, tzinfo=UTC)
    )
    service, publish = _service()
    service.sync_user = SimpleNamespace(system=AsyncMock())
    service.subscription_dao.get_current.return_value.traffic_limit_strategy = (
        TrafficLimitStrategy.NO_RESET
    )
    remna_user = SimpleNamespace(
        uuid=UUID("00000000-0000-0000-0000-000000000042"),
        traffic_limit_bytes=100,
        traffic_limit_strategy=TrafficLimitStrategy.MONTH_ROLLING,
        created_at=datetime(2026, 1, 15, tzinfo=UTC),
        last_traffic_reset_at=datetime(2026, 10, 3, 12, tzinfo=UTC),
    )

    await service.handle_user_event("user.limited", remna_user)

    publish.assert_awaited_once()
    event = publish.await_args.args[0]
    assert isinstance(event, SubscriptionLimitedEvent)
    assert event.traffic_strategy == TrafficLimitStrategy.MONTH_ROLLING
    assert event.reset_at == datetime(2026, 10, 15, 0, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    ("hours", "day", "notification_type"),
    [
        (-72, 3, UserNotificationType.EXPIRES_IN_3_DAYS),
        (-48, 2, UserNotificationType.EXPIRES_IN_2_DAYS),
        (-24, 1, UserNotificationType.EXPIRES_IN_1_DAY),
    ],
)
async def test_remnawave_28_upcoming_expiration_event(
    hours: int,
    day: int,
    notification_type: UserNotificationType,
) -> None:
    service, publish = _service()
    remna_user = SimpleNamespace(
        uuid=UUID("00000000-0000-0000-0000-000000000042"),
        telegram_id=123,
        expire_at=datetime(2026, 8, 10, tzinfo=UTC),
    )

    await service.handle_user_event("user.expiration", remna_user, expiration_hours=hours)

    event = publish.await_args.args[0]
    assert isinstance(event, SubscriptionExpiresEvent)
    assert event.day == day
    assert event.notification_type == notification_type


async def test_remnawave_28_expired_one_day_ago_event() -> None:
    service, publish = _service()
    remna_user = SimpleNamespace(
        uuid=UUID("00000000-0000-0000-0000-000000000042"),
        telegram_id=123,
        expire_at=datetime(2026, 8, 10, tzinfo=UTC),
    )

    await service.handle_user_event("user.expiration", remna_user, expiration_hours=24)

    event = publish.await_args.args[0]
    assert isinstance(event, SubscriptionExpiredAgoEvent)
    assert event.day == 1
    assert event.notification_type == UserNotificationType.EXPIRED_1_DAY_AGO


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"meta": {"expiration": -72}}, -72),
        ({"meta": {"expiration": 24.0}}, 24),
        ({"meta": None}, None),
        ({"meta": {"expiration": -24.5}}, None),
    ],
)
def test_extract_expiration_hours(payload: dict, expected: int | None) -> None:
    assert extract_expiration_hours(payload) == expected

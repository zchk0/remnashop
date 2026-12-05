from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, call

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.common import Remnawave
from src.application.common.dao import UserDao
from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.dto import UserDto
from src.application.dto.statistics import UserYearlyStatsDto
from src.application.services.traffic_ranking import LifetimeTrafficRanking
from src.core.enums import Currency
from src.web.endpoints.devices import DeviceAuthContext, get_device_auth_context, router

NOW = datetime(2026, 12, 4, tzinfo=UTC)
START = datetime(2026, 1, 1, tzinfo=UTC)
AFTER_NEW_YEAR = datetime(2027, 1, 2, tzinfo=UTC)


@pytest.fixture
def get_all_panel_users() -> AsyncMock:
    return AsyncMock(return_value=[])


@pytest.fixture
def yearly_stats_app(
    get_all_panel_users: AsyncMock,
) -> tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock]:
    user = UserDto(id=7, telegram_id=42, name="User", referral_code="code", created_at=START)
    get_user = AsyncMock(return_value=user)
    get_yearly_stats = AsyncMock(
        return_value=UserYearlyStatsDto(
            invited_count=9,
            referral_rank=3,
            invited_with_purchase_count=4,
            referral_bonus_days=12,
            referral_bonus_points=2,
            applied_promocode_count=1,
            completed_task_count=5,
            purchase_count=1,
            renewal_count=2,
            spent_by_currency={Currency.RUB: Decimal("99.10")},
        )
    )
    get_panel_users = AsyncMock(return_value=[])
    remnawave = cast(
        Remnawave,
        SimpleNamespace(
            get_users_by_telegram_id=get_panel_users,
            get_all_users=get_all_panel_users,
        ),
    )

    dependencies = {
        UserDao: SimpleNamespace(get_by_telegram_id=get_user),
        UserStatisticsDao: SimpleNamespace(get_yearly_stats=get_yearly_stats),
        Remnawave: remnawave,
        LifetimeTrafficRanking: LifetimeTrafficRanking(remnawave),
    }

    class FakeContainer:
        async def get(self, dependency, component=""):
            return dependencies[dependency]

    app = FastAPI()

    @app.middleware("http")
    async def inject_container(request, call_next):
        request.state.dishka_container = FakeContainer()
        return await call_next(request)

    app.dependency_overrides[get_device_auth_context] = lambda: DeviceAuthContext(telegram_id=42)
    app.include_router(router)
    return app, get_user, get_yearly_stats, get_panel_users


@pytest.mark.parametrize("lifetime_traffic", [123456, 0, None])
def test_yearly_stats_returns_lifetime_traffic_and_survives_panel_failure(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    lifetime_traffic: int | None,
) -> None:
    app, get_user, get_yearly_stats, get_panel_users = yearly_stats_app
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: NOW)
    monkeypatch.setattr("src.application.dto.user.datetime_now", lambda: NOW)
    get_panel_users.return_value = [
        SimpleNamespace(lifetime_used_traffic_bytes=lifetime_traffic, used_traffic_bytes=999)
    ]
    if lifetime_traffic is None:
        get_panel_users.side_effect = TimeoutError

    with TestClient(app) as client:
        response = client.get("/api/user/stats/yearly?telegram_id=43")
        assert response.status_code == 200
        data = response.json()["data"]
        assert datetime.fromisoformat(data["registered_at"]) == START
        assert datetime.fromisoformat(data["period_start"]) == START
        assert datetime.fromisoformat(data["period_end"]) == NOW
        assert data["days_since_registration"] == (NOW - START).days
        assert data["invited_count"] == 9
        assert data["referral_rank"] == 3
        assert data["invited_with_purchase_count"] == 4
        assert data["referral_bonus_days"] == 12
        assert data["referral_bonus_points"] == 2
        assert data["applied_promocode_count"] == 1
        assert data["completed_task_count"] == 5
        assert data["purchase_count"] == 1
        assert data["renewal_count"] == 2
        assert data["spent_by_currency"] == {"RUB": "99.10"}
        assert data["traffic_lifetime_bytes"] == lifetime_traffic
        assert "traffic_year_bytes" not in data

        app.dependency_overrides[get_device_auth_context] = lambda: DeviceAuthContext()
        assert client.get("/api/user/stats/yearly?telegram_id=42").status_code == 403

    get_user.assert_awaited_once_with(42)
    get_yearly_stats.assert_awaited_once_with(7, START, NOW)
    get_panel_users.assert_awaited_once_with(42)


@pytest.mark.parametrize(
    ("year", "start", "end"),
    [
        (2026, START, datetime(2027, 1, 1, tzinfo=UTC)),
        (2027, datetime(2027, 1, 1, tzinfo=UTC), AFTER_NEW_YEAR),
        (2024, datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC)),
    ],
)
def test_yearly_stats_uses_requested_year(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    year: int,
    start: datetime,
    end: datetime,
) -> None:
    app, _, get_yearly_stats, _ = yearly_stats_app
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: AFTER_NEW_YEAR)

    with TestClient(app) as client:
        response = client.get("/api/user/stats/yearly", params={"year": year})

    assert response.status_code == 200
    data = response.json()["data"]
    assert datetime.fromisoformat(data["period_start"]) == start
    assert datetime.fromisoformat(data["period_end"]) == end
    assert data["traffic_percentile"] is None
    get_yearly_stats.assert_awaited_once_with(7, start, end)


@pytest.mark.parametrize("year", [2023, 2028])
def test_yearly_stats_rejects_out_of_range_year(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    year: int,
) -> None:
    app, _, get_yearly_stats, get_panel_users = yearly_stats_app
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: AFTER_NEW_YEAR)

    with TestClient(app) as client:
        response = client.get("/api/user/stats/yearly", params={"year": year})

    assert response.status_code == 400
    get_yearly_stats.assert_not_awaited()
    get_panel_users.assert_not_awaited()


def test_yearly_stats_ranks_lifetime_traffic_across_panel_pages(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    get_all_panel_users: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _, _, get_panel_users = yearly_stats_app
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: AFTER_NEW_YEAR)
    get_panel_users.return_value = [
        SimpleNamespace(lifetime_used_traffic_bytes=20),
        SimpleNamespace(lifetime_used_traffic_bytes=40),
    ]
    get_all_panel_users.side_effect = [
        [
            SimpleNamespace(id=1, telegram_id=42, lifetime_used_traffic_bytes=100),
            SimpleNamespace(id=2, telegram_id=43, lifetime_used_traffic_bytes=35),
            SimpleNamespace(id=3, telegram_id=44, lifetime_used_traffic_bytes=60),
            SimpleNamespace(id=4, telegram_id=None, lifetime_used_traffic_bytes=1000),
        ],
        [
            SimpleNamespace(id=2, telegram_id=43, lifetime_used_traffic_bytes=35),
            SimpleNamespace(id=5, telegram_id=43, lifetime_used_traffic_bytes=35),
            SimpleNamespace(id=6, telegram_id=45, lifetime_used_traffic_bytes=40),
            SimpleNamespace(id=7, telegram_id=46, lifetime_used_traffic_bytes=0),
            SimpleNamespace(id=8, telegram_id=47, lifetime_used_traffic_bytes=10),
        ],
        [],
    ]

    with TestClient(app) as client:
        response = client.get("/api/user/stats/yearly", params={"year": 2026})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["traffic_lifetime_bytes"] == 60
        assert data["traffic_percentile"] == 17

        get_panel_users.return_value[1].lifetime_used_traffic_bytes = 50
        response = client.get("/api/user/stats/yearly", params={"year": 2027})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["traffic_lifetime_bytes"] == 70
        assert data["traffic_percentile"] == 1

    assert get_all_panel_users.await_args_list == [
        call(limit=250, offset=0, telegram_linked_only=True),
        call(limit=250, offset=4, telegram_linked_only=True),
        call(limit=250, offset=9, telegram_linked_only=True),
    ]


def test_yearly_stats_returns_lifetime_traffic_when_ranking_is_unavailable(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    get_all_panel_users: AsyncMock,
) -> None:
    app, _, _, get_panel_users = yearly_stats_app
    get_panel_users.return_value = [SimpleNamespace(lifetime_used_traffic_bytes=123)]
    get_all_panel_users.side_effect = TimeoutError

    with TestClient(app) as client:
        for _ in range(2):
            response = client.get("/api/user/stats/yearly")
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["traffic_lifetime_bytes"] == 123
            assert data["traffic_percentile"] is None

    get_all_panel_users.assert_awaited_once()

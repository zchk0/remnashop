from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.common import Remnawave
from src.application.common.dao import UserDao
from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.dto import UserDto
from src.application.dto.statistics import UserYearlyStatsDto
from src.core.enums import Currency
from src.web.endpoints.devices import DeviceAuthContext, get_device_auth_context, router

NOW = datetime(2026, 12, 4, tzinfo=UTC)
START = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("lifetime_traffic", [123456, 0, None])
def test_yearly_stats_returns_lifetime_traffic_and_survives_panel_failure(
    monkeypatch: pytest.MonkeyPatch, lifetime_traffic: int | None
) -> None:
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: NOW)
    monkeypatch.setattr("src.application.dto.user.datetime_now", lambda: NOW)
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
    get_panel_users = AsyncMock(
        return_value=[
            SimpleNamespace(lifetime_used_traffic_bytes=lifetime_traffic, used_traffic_bytes=999)
        ]
    )
    if lifetime_traffic is None:
        get_panel_users.side_effect = TimeoutError

    dependencies = {
        UserDao: SimpleNamespace(get_by_telegram_id=get_user),
        UserStatisticsDao: SimpleNamespace(get_yearly_stats=get_yearly_stats),
        Remnawave: SimpleNamespace(get_users_by_telegram_id=get_panel_users),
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

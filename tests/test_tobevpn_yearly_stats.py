from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, call

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.common import Remnawave
from src.application.common.dao import PromocodeDao, SubscriptionDao, TransactionDao, UserDao
from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.common.uow import UnitOfWork
from src.application.dto import PromocodeDto, UserDto
from src.application.dto.statistics import UserYearlyStatsDto, YearlyRewardDto
from src.application.services.traffic_ranking import LifetimeTrafficRanking
from src.application.services.yearly_rewards import YearlyRewardService
from src.application.use_cases.promocode.queries.validate import (
    ValidatePromocode,
    ValidatePromocodeDto,
)
from src.core.enums import (
    Currency,
    PromocodeActivationStatus,
    PromocodeRewardType,
    SubscriptionStatus,
)
from src.core.exceptions import PromocodeAlreadyActivatedError, PromocodeNotAvailableError
from src.web.endpoints.devices import DeviceAuthContext, get_device_auth_context, router

NOW = datetime(2026, 12, 4, tzinfo=UTC)
START = datetime(2026, 1, 1, tzinfo=UTC)
AFTER_NEW_YEAR = datetime(2027, 1, 2, tzinfo=UTC)
CAMPAIGN_START = datetime(2026, 12, 31, 10, tzinfo=UTC)
ISSUE_END = datetime(2027, 1, 15, 12, tzinfo=UTC)
REDEEM_END = datetime(2027, 1, 31, 17, tzinfo=UTC)


@pytest.fixture
def get_all_panel_users() -> AsyncMock:
    return AsyncMock(return_value=[])


@pytest.fixture
def get_reward() -> AsyncMock:
    return AsyncMock(return_value=None)


@pytest.fixture
def yearly_stats_app(
    get_all_panel_users: AsyncMock,
    get_reward: AsyncMock,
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
        YearlyRewardService: SimpleNamespace(get_reward=get_reward),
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
        assert data["reward"] is None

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


@pytest.mark.parametrize(
    ("now", "period_end"),
    [(CAMPAIGN_START, CAMPAIGN_START), (AFTER_NEW_YEAR, datetime(2027, 1, 1, tzinfo=UTC))],
)
def test_yearly_stats_returns_reward_for_explicit_year(
    yearly_stats_app: tuple[FastAPI, AsyncMock, AsyncMock, AsyncMock],
    get_reward: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    period_end: datetime,
) -> None:
    app, get_user, get_yearly_stats, _ = yearly_stats_app
    monkeypatch.setattr("src.web.endpoints.devices._utcnow", lambda: now)
    get_reward.side_effect = [
        YearlyRewardDto(
            code="NY26-BIG-THANKS",
            title="👑 Легенда свободного интернета",
            description="+21 день к подписке и сброс использованного трафика",
            expires_at=REDEEM_END,
            claimed=False,
        ),
        None,
    ]

    with TestClient(app) as client:
        response = client.get("/api/user/stats/yearly?year=2026")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        data = response.json()["data"]
        assert datetime.fromisoformat(data["period_end"]) == period_end
        get_yearly_stats.assert_awaited_once_with(7, START, period_end)
        assert data["reward"] == {
            "type": "promocode",
            "code": "NY26-BIG-THANKS",
            "title": "👑 Легенда свободного интернета",
            "description": "+21 день к подписке и сброс использованного трафика",
            "expires_at": "2027-01-31T17:00:00Z",
            "claimed": False,
        }
        assert client.get("/api/user/stats/yearly").json()["data"]["reward"] is None

    assert get_reward.await_args_list == [
        call(get_user.return_value, year, get_yearly_stats.return_value, now)
        for year in (2026, None)
    ]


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


LOYALTY_CUTOFF = datetime(2026, 9, 1, tzinfo=UTC)
NEW_USER = LOYALTY_CUTOFF + timedelta(seconds=1)


def _stats(rub: str = "0", invited: int = 0, renewed: int = 0) -> UserYearlyStatsDto:
    return UserYearlyStatsDto(
        invited_count=invited,
        referral_rank=None,
        invited_with_purchase_count=invited,
        referral_bonus_days=0,
        referral_bonus_points=0,
        applied_promocode_count=0,
        completed_task_count=0,
        purchase_count=0,
        renewal_count=renewed,
        spent_by_currency={Currency.RUB: Decimal(rub), Currency.USD: Decimal("2500")},
    )


def _promo(code: str, days: int) -> PromocodeDto:
    return PromocodeDto(
        id=26,
        code=code,
        yearly_reward_key=code,
        is_active=True,
        reward_type=PromocodeRewardType.DURATION,
        reward=days,
        expires_at=REDEEM_END,
        reset_traffic=True,
    )


@pytest.fixture
def user() -> UserDto:
    return UserDto(id=7, name="User", referral_code="code", created_at=NEW_USER)


@pytest.fixture
def service() -> YearlyRewardService:
    promocodes = AsyncMock(spec=PromocodeDao)
    promocodes.get_yearly_reward_grant.return_value = None
    promocodes.get_activation_by_user.return_value = None
    transactions = AsyncMock(spec=TransactionDao)
    transactions.has_paid_subscription.return_value = True
    subscriptions = AsyncMock(spec=SubscriptionDao)
    subscriptions.get_current.return_value = SimpleNamespace(
        id=8,
        plan_snapshot=SimpleNamespace(id=9),
        created_at=NEW_USER,
        expire_at=REDEEM_END,
        is_trial=False,
        is_unlimited=False,
        status=SubscriptionStatus.ACTIVE,
    )
    return YearlyRewardService(promocodes, transactions, subscriptions, AsyncMock(spec=UnitOfWork))


@pytest.mark.parametrize(
    ("rub", "invited", "renewed", "registered_at", "code", "days"),
    [
        ("1500", 2, 2, LOYALTY_CUTOFF, "NY26-BIG-THANKS", 21),
        ("1499.99", 2, 2, LOYALTY_CUTOFF, "NY26-THANKS", 14),
        ("900", 2, 2, LOYALTY_CUTOFF, "NY26-THANKS", 14),
        ("899.99", 2, 2, LOYALTY_CUTOFF, "NY26-FRIENDS", 14),
        ("0", 1, 2, LOYALTY_CUTOFF, "NY26-RENEW", 10),
        ("0", 0, 1, LOYALTY_CUTOFF, "NY26-LOYAL", 7),
        ("0", 0, 1, NEW_USER, "NY26-GIFT", 3),
    ],
)
async def test_issues_highest_priority_reward(
    service, user, rub, invited, renewed, registered_at, code, days
) -> None:
    user.created_at = registered_at
    promo = _promo(code, days)
    service.promocode_dao.get_yearly_reward_promocode.return_value = promo
    service.promocode_dao.get_yearly_reward_grant.side_effect = [None, promo]

    reward = await service.get_reward(user, 2026, _stats(rub, invited, renewed), CAMPAIGN_START)

    assert reward is not None
    assert reward.code == code
    assert reward.description.startswith(f"+{days} ")
    assert reward.expires_at == REDEEM_END
    assert reward.claimed is False
    service.promocode_dao.get_yearly_reward_promocode.assert_awaited_once_with(code)
    service.promocode_dao.issue_yearly_reward.assert_awaited_once_with(7, 2026, promo.id)
    service.transaction_dao.has_paid_subscription.assert_awaited_once_with(7, 8, 9, NEW_USER)
    service.uow.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "year, now", [(None, CAMPAIGN_START), (2027, CAMPAIGN_START), (2026, REDEEM_END)]
)
async def test_ignores_other_years_and_expired_campaign(service, user, year, now) -> None:
    assert await service.get_reward(user, year, _stats(), now) is None
    service.promocode_dao.get_yearly_reward_grant.assert_not_awaited()


@pytest.mark.parametrize("now", [CAMPAIGN_START - timedelta(microseconds=1), ISSUE_END])
async def test_does_not_issue_outside_issue_window(service, user, now) -> None:
    assert await service.get_reward(user, 2026, _stats(), now) is None
    service.subscription_dao.get_current.assert_not_awaited()
    service.promocode_dao.issue_yearly_reward.assert_not_awaited()


@pytest.mark.parametrize("reason", ["expired", "trial", "free", "unlimited", "disabled"])
async def test_does_not_issue_without_an_eligible_paid_subscription(service, user, reason) -> None:
    subscription = service.subscription_dao.get_current.return_value
    if reason == "expired":
        subscription.expire_at = CAMPAIGN_START
    elif reason == "trial":
        subscription.is_trial = True
    elif reason == "free":
        service.transaction_dao.has_paid_subscription.return_value = False
    elif reason == "unlimited":
        subscription.is_unlimited = True
    else:
        subscription.status = SubscriptionStatus.DISABLED

    assert await service.get_reward(user, 2026, _stats("1500"), CAMPAIGN_START) is None
    service.promocode_dao.issue_yearly_reward.assert_not_awaited()


@pytest.mark.parametrize(
    "first_request_at", [CAMPAIGN_START, ISSUE_END - timedelta(microseconds=1)]
)
async def test_concurrent_requests_use_saved_assignment_even_after_issue_window(
    service, user, first_request_at
):
    candidate = _promo("NY26-BIG-THANKS", 21)
    saved = replace(_promo("NY26-GIFT", 3), id=27)
    service.promocode_dao.get_yearly_reward_promocode.return_value = candidate
    service.promocode_dao.get_yearly_reward_grant.side_effect = [None, saved, saved]
    service.promocode_dao.get_activation_by_user.side_effect = [
        SimpleNamespace(status=PromocodeActivationStatus.PENDING),
        SimpleNamespace(status=PromocodeActivationStatus.APPLIED),
    ]
    service.subscription_dao.get_current.return_value.status = SubscriptionStatus.LIMITED

    first = await service.get_reward(user, 2026, _stats("1500"), first_request_at)
    later = await service.get_reward(user, 2026, _stats("2000"), ISSUE_END)

    assert first is not None and later is not None
    assert first.code == later.code == "NY26-GIFT"
    assert first.claimed is False and later.claimed is True
    service.promocode_dao.issue_yearly_reward.assert_awaited_once()
    service.subscription_dao.get_current.assert_awaited_once()
    service.promocode_dao.get_activation_by_user.assert_awaited_with(saved.id, user.id)


async def test_only_recipient_can_redeem_the_assigned_code_once(service, user, monkeypatch):
    monkeypatch.setattr(
        "src.application.use_cases.promocode.queries.validate.datetime_now", lambda: CAMPAIGN_START
    )
    promo = replace(_promo("NY26-GIFT", 3), is_reusable=True)
    service.promocode_dao.get_by_code.return_value = promo
    service.promocode_dao.has_yearly_reward_grant.side_effect = [False, True, True]
    validator = ValidatePromocode(
        service.promocode_dao, AsyncMock(spec=UserDao), service.subscription_dao
    )
    data = ValidatePromocodeDto(code=promo.code, user=user)

    with pytest.raises(PromocodeNotAvailableError):
        await validator(user, data)
    service.subscription_dao.get_current.assert_not_awaited()
    assert await validator(user, data) == promo
    service.promocode_dao.has_yearly_reward_grant.assert_awaited_with(user.id, promo.id)

    service.promocode_dao.get_activation_by_user.return_value = SimpleNamespace(
        status=PromocodeActivationStatus.APPLIED
    )
    with pytest.raises(PromocodeAlreadyActivatedError):
        await validator(user, data)

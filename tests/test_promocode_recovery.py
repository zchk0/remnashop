from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.application.dto import PromocodeDto
from src.application.dto.promocode import PromocodeActivationDto
from src.application.use_cases.promocode.commands.activate import (
    PROMOCODE_ACTIVATION_MAX_ATTEMPTS,
    ActivatePromocode,
    ActivatePromocodeDto,
    _PermanentActivationError,
    get_promocode_retry_delay,
)
from src.application.use_cases.promocode.queries.validate import ValidatePromocode
from src.core.enums import (
    PromocodeActivationStatus,
    PromocodeRemoteAction,
    PromocodeRewardType,
    SubscriptionStatus,
)
from src.core.exceptions import PromocodeNotAvailableError


class _FakeUnitOfWork:
    def __init__(self) -> None:
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    async def __aenter__(self) -> "_FakeUnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type:
            await self.rollback()


def _activation(*, attempt_count: int = 0, reset_traffic: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        status=PromocodeActivationStatus.PENDING,
        attempt_count=attempt_count,
        reset_traffic=reset_traffic,
    )


def _use_case(activation: SimpleNamespace) -> tuple[ActivatePromocode, SimpleNamespace]:
    dao = SimpleNamespace(
        get_activation_by_request_id=AsyncMock(return_value=activation),
        record_activation_failure=AsyncMock(),
    )
    use_case = ActivatePromocode.__new__(ActivatePromocode)
    use_case.uow = _FakeUnitOfWork()
    use_case.promocode_dao = dao
    return use_case, dao


def test_promocode_retry_delay_is_bounded() -> None:
    assert get_promocode_retry_delay(1).total_seconds() == 60
    assert get_promocode_retry_delay(4).total_seconds() == 900
    assert get_promocode_retry_delay(100).total_seconds() == 21600


@pytest.mark.asyncio
async def test_transient_failure_is_rescheduled() -> None:
    use_case, dao = _use_case(_activation())

    await use_case._record_activation_error(uuid4(), RuntimeError("temporary"))

    call = dao.record_activation_failure.await_args.kwargs
    assert call["status"] == PromocodeActivationStatus.PENDING
    assert call["attempt_count"] == 1
    assert call["next_retry_at"] is not None


@pytest.mark.asyncio
async def test_exhausted_failure_requires_review() -> None:
    use_case, dao = _use_case(_activation(attempt_count=PROMOCODE_ACTIVATION_MAX_ATTEMPTS - 1))

    await use_case._record_activation_error(uuid4(), RuntimeError("still failing"))

    call = dao.record_activation_failure.await_args.kwargs
    assert call["status"] == PromocodeActivationStatus.REQUIRES_REVIEW
    assert call["next_retry_at"] is None


@pytest.mark.asyncio
async def test_reset_traffic_is_not_retried_after_unknown_result() -> None:
    use_case, dao = _use_case(_activation(reset_traffic=True))

    await use_case._record_activation_error(uuid4(), RuntimeError("response lost"))

    call = dao.record_activation_failure.await_args.kwargs
    assert call["status"] == PromocodeActivationStatus.REQUIRES_REVIEW
    assert call["attempt_count"] == 1
    assert call["next_retry_at"] is None


@pytest.mark.asyncio
async def test_permanent_failure_is_terminal() -> None:
    use_case, dao = _use_case(_activation())

    await use_case._record_activation_error(
        uuid4(),
        _PermanentActivationError("invalid reservation"),
    )

    call = dao.record_activation_failure.await_args.kwargs
    assert call["status"] == PromocodeActivationStatus.FAILED
    assert call["next_retry_at"] is None


@pytest.mark.asyncio
async def test_duration_reward_updates_only_expiration_in_remnawave() -> None:
    remna_id = uuid4()
    expire_at = datetime(2030, 9, 27, tzinfo=UTC)
    subscription = SimpleNamespace(
        user_remna_id=remna_id,
        grace_until=None,
        expiry_disabled_at=None,
        expire_at=expire_at,
        status=SubscriptionStatus.ACTIVE,
        url="old-url",
    )
    remna_user = SimpleNamespace(
        status=SubscriptionStatus.ACTIVE.value,
        expire_at=expire_at,
        subscription_url="new-url",
    )
    remnawave = SimpleNamespace(
        update_user_expire_at=AsyncMock(return_value=remna_user),
        reset_traffic=AsyncMock(),
        update_user_subscription=AsyncMock(),
        update_user_traffic_limit=AsyncMock(),
        update_user_device_limit=AsyncMock(),
    )
    subscription_dao = SimpleNamespace(
        get_by_remna_id=AsyncMock(return_value=subscription),
        update=AsyncMock(),
    )
    use_case = ActivatePromocode.__new__(ActivatePromocode)
    use_case.remnawave = remnawave
    use_case.subscription_dao = subscription_dao
    activation = SimpleNamespace(
        target_remna_id=remna_id,
        remote_action=PromocodeRemoteAction.UPDATE_SUBSCRIPTION,
        reward_type_snapshot=PromocodeRewardType.DURATION,
        reset_traffic=False,
    )

    await use_case._apply_remote_action(SimpleNamespace(), activation)

    remnawave.update_user_expire_at.assert_awaited_once_with(remna_id, expire_at)
    remnawave.reset_traffic.assert_not_awaited()
    remnawave.update_user_subscription.assert_not_awaited()
    remnawave.update_user_traffic_limit.assert_not_awaited()
    remnawave.update_user_device_limit.assert_not_awaited()
    subscription_dao.update.assert_awaited_once_with(subscription)


@pytest.mark.parametrize("lost_reply", [False, True])
async def test_duration_reset_runs_once_and_preserves_a_replay_safe_state(lost_reply: bool) -> None:
    remna_id = uuid4()
    until = datetime(2030, 10, 11, tzinfo=UTC)
    user = SimpleNamespace(id=7)
    subscription = SimpleNamespace(
        id=1,
        user_id=user.id,
        user_remna_id=remna_id,
        grace_until=None,
        expiry_disabled_at=None,
        expire_at=until,
        url="old-url",
        status=SubscriptionStatus.LIMITED,
    )
    activation = PromocodeActivationDto(
        promocode_id=1,
        user_id=user.id,
        activated_at=datetime.now(UTC),
        code_snapshot="GIFT14",
        reward_type_snapshot=PromocodeRewardType.DURATION,
        reward_snapshot=14,
        request_id=uuid4(),
        status=PromocodeActivationStatus.PENDING,
        remote_action=PromocodeRemoteAction.UPDATE_SUBSCRIPTION,
        target_subscription_id=subscription.id,
        reset_traffic=True,
    )
    current_promo = PromocodeDto(
        id=1, code="GIFT14", is_active=True, reward_type=PromocodeRewardType.DURATION, reward=14
    )
    reset_result = SimpleNamespace(
        status=SubscriptionStatus.ACTIVE.value,
        expire_at=until,
        subscription_url="new-url",
    )
    uow = _FakeUnitOfWork()

    async def record_failure(**values) -> None:
        activation.status = values["status"]

    async def mark_applied(_request_id) -> None:
        activation.status = PromocodeActivationStatus.APPLIED

    async def reset_traffic(_reference):
        assert activation.status == PromocodeActivationStatus.REQUIRES_REVIEW
        uow.commit.assert_awaited_once()
        if lost_reply:
            raise TimeoutError("panel reply lost")
        return reset_result

    use_case = ActivatePromocode.__new__(ActivatePromocode)
    use_case.uow = uow
    use_case.promocode_dao = SimpleNamespace(
        get_activation_by_request_id=AsyncMock(return_value=activation),
        get_by_id=AsyncMock(return_value=current_promo),
        record_activation_failure=AsyncMock(side_effect=record_failure),
        mark_activation_applied=AsyncMock(side_effect=mark_applied),
    )
    use_case.user_dao = SimpleNamespace(get_by_id=AsyncMock(return_value=user))
    use_case.subscription_dao = SimpleNamespace(
        get_by_id=AsyncMock(return_value=subscription),
        get_current=AsyncMock(return_value=subscription),
        update=AsyncMock(),
    )
    use_case.remnawave = SimpleNamespace(
        update_user_expire_at=AsyncMock(),
        reset_traffic=AsyncMock(side_effect=reset_traffic),
    )

    request = ActivatePromocodeDto(code="GIFT14", user=user, request_id=activation.request_id)
    if lost_reply:
        with pytest.raises(TimeoutError):
            await use_case._execute(user, request)
        with pytest.raises(PromocodeNotAvailableError, match="requires manual review"):
            await use_case._execute(user, request)
        assert activation.status == PromocodeActivationStatus.REQUIRES_REVIEW
    else:
        assert (await use_case._execute(user, request)).reset_traffic is True
        assert (await use_case._execute(user, request)).reset_traffic is True
        assert subscription.status == SubscriptionStatus.ACTIVE
        assert activation.status == PromocodeActivationStatus.APPLIED

    use_case.remnawave.update_user_expire_at.assert_awaited_once_with(remna_id, until)
    use_case.remnawave.reset_traffic.assert_awaited_once_with(remna_id)


def test_expired_duration_reward_starts_from_activation_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2030, 9, 27, 12, tzinfo=UTC)
    expired_at = datetime(2030, 9, 20, 12, tzinfo=UTC)
    subscription = SimpleNamespace(expire_at=expired_at)
    promo = SimpleNamespace(reward=1, reset_traffic=False)
    monkeypatch.setattr(
        "src.application.use_cases.promocode.commands.activate.datetime_now",
        lambda: now,
    )

    reward = ActivatePromocode._prepare_duration(promo, subscription)

    assert subscription.expire_at == datetime(2030, 9, 28, 12, tzinfo=UTC)
    assert reward.subscription_update is subscription


def test_active_duration_reward_extends_existing_expiration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2030, 9, 27, 12, tzinfo=UTC)
    active_until = datetime(2030, 10, 20, 12, tzinfo=UTC)
    subscription = SimpleNamespace(expire_at=active_until)
    promo = SimpleNamespace(reward=1, reset_traffic=True)
    monkeypatch.setattr(
        "src.application.use_cases.promocode.commands.activate.datetime_now",
        lambda: now,
    )

    reward = ActivatePromocode._prepare_duration(promo, subscription)

    assert subscription.expire_at == datetime(2030, 10, 21, 12, tzinfo=UTC)
    assert reward.reset_traffic is True


def test_duration_reward_accepts_expired_but_not_disabled_subscription() -> None:
    expired = SimpleNamespace(status=SubscriptionStatus.EXPIRED, is_active=False)
    disabled = SimpleNamespace(status=SubscriptionStatus.DISABLED, is_active=False)

    assert ValidatePromocode._can_apply_to_subscription(
        PromocodeRewardType.DURATION,
        expired,
    )
    assert not ValidatePromocode._can_apply_to_subscription(
        PromocodeRewardType.DURATION,
        disabled,
        reset_traffic=True,
    )


def test_duration_reward_can_apply_to_traffic_limited_subscription_only_with_reset() -> None:
    limited = SimpleNamespace(status=SubscriptionStatus.LIMITED, is_active=False)
    assert not ValidatePromocode._can_apply_to_subscription(PromocodeRewardType.DURATION, limited)
    assert ValidatePromocode._can_apply_to_subscription(
        PromocodeRewardType.DURATION,
        limited,
        reset_traffic=True,
    )

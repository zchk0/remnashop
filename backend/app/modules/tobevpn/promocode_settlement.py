import asyncio
from datetime import timedelta
from typing import Final, Optional, TypeGuard

from loguru import logger

from app.core.constants import ZERO_AMOUNT
from app.core.db.uow import UnitOfWork
from app.core.enums import (
    AddOnType,
    Currency,
    PromocodeRewardType,
    PurchaseType,
    SubscriptionStatus,
)
from app.core.error_codes import ErrorCode
from app.core.exceptions import AppError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.ports import EventPublisher
from app.modules.plans import PlanRepository
from app.modules.promocodes import PromocodeActivatedEvent, PromocodeRepository
from app.modules.subscriptions import (
    GrantAddOnDto,
    GrantAddOnUseCase,
    PlanSnapshot,
    PurchaseSubscriptionDto,
    PurchaseSubscriptionUseCase,
    ResetSubscriptionTrafficUseCase,
    SubscriptionRepository,
)
from app.modules.tobevpn.activation_repository import PromocodeActivationRepository
from app.modules.tobevpn.dto import DeviceActivationDto
from app.modules.tobevpn.exceptions import PromocodePendingError, PromocodeRefusedError
from app.modules.users import UpdateUserDto, UserDto, UserRepository

# longer than any attempt: what is still leased after it was left by a dead process
ACTIVATION_LEASE: Final[timedelta] = timedelta(minutes=2)
_RETRY_DELAYS_S: Final[tuple[int, ...]] = (60, 120, 300, 900, 1800, 3600, 7200)
# another attempt under the same key is at it
_PASSING_CODES: Final[frozenset[ErrorCode]] = frozenset(
    {ErrorCode.PURCHASE_IN_PROGRESS, ErrorCode.PURCHASE_SUPERSEDED}
)


def _is_refusal(error: Exception) -> TypeGuard[AppError]:
    return (
        isinstance(error, (ValidationError, NotFoundError, PermissionDeniedError))
        and error.code not in _PASSING_CODES
    )


class PromocodeSettlement:
    """Gives the reward of a reserved activation, once however many times it is run."""

    def __init__(
        self,
        activations: PromocodeActivationRepository,
        promocode_repository: PromocodeRepository,
        plan_repository: PlanRepository,
        subscription_repository: SubscriptionRepository,
        user_repository: UserRepository,
        purchase_subscription_use_case: PurchaseSubscriptionUseCase,
        grant_addon_use_case: GrantAddOnUseCase,
        reset_subscription_traffic_use_case: ResetSubscriptionTrafficUseCase,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._activations = activations
        self._promocode_repository = promocode_repository
        self._plan_repository = plan_repository
        self._subscription_repository = subscription_repository
        self._user_repository = user_repository
        self._purchase_subscription_use_case = purchase_subscription_use_case
        self._grant_addon_use_case = grant_addon_use_case
        self._reset_subscription_traffic_use_case = reset_subscription_traffic_use_case
        self._event_publisher = event_publisher
        self._uow = uow

    async def settle(
        self, activation: DeviceActivationDto, user: UserDto, *, timeout_s: float
    ) -> None:
        """Raises PromocodeRefusedError with the code given back, or PromocodePendingError
        when the outcome isn't known yet."""
        try:
            async with asyncio.timeout(timeout_s):
                await self._give(activation, user)
                await self._finish(activation, user)
        except Exception as error:
            if _is_refusal(error) and await self._release(activation):
                logger.info(f"{user.log} Promocode activation '{activation.id}' refused: {error}")
                raise PromocodeRefusedError(error.code) from error
            await self._postpone(activation, error, is_final=_is_refusal(error))
            raise PromocodePendingError from error
        logger.info(f"{user.log} Activated promocode '{activation.code}' from the app")

    async def _give(self, activation: DeviceActivationDto, user: UserDto) -> None:
        reward_type = activation.reward_type
        if reward_type is PromocodeRewardType.DURATION:
            await self._extend(activation, user)
        elif reward_type in (PromocodeRewardType.TRAFFIC, PromocodeRewardType.DEVICES):
            await self._grant_addon(activation)
        elif reward_type is PromocodeRewardType.SUBSCRIPTION:
            await self._grant_subscription(activation, user)

    async def _finish(self, activation: DeviceActivationDto, user: UserDto) -> None:
        async with self._uow:
            if await self._activations.mark_applied(activation.id):
                await self._event_publisher.publish(
                    PromocodeActivatedEvent(
                        user=user,
                        promocode_id=activation.promocode_id,
                        reward_type=activation.reward_type,
                    )
                )

    async def _extend(self, activation: DeviceActivationDto, user: UserDto) -> None:
        assert activation.reward is not None
        target_id = self._target_id(activation)
        async with self._uow:
            target = await self._subscription_repository.get_by_id(target_id)
        renewed = await self._purchase_subscription_use_case(
            user,
            PurchaseSubscriptionDto(
                user_id=user.id,
                plan_snapshot=target.plan_snapshot,
                duration_days=activation.reward,
                price_paid=ZERO_AMOUNT,
                currency=Currency.USD,
                purchase_type=PurchaseType.RENEW,
                target_subscription_id=target_id,
                idempotency_key=activation.reward_key,
                is_order=False,
                reset_traffic=activation.reset_traffic,
                exact_days=True,
                # days earned before a plan change still belong to the customer
                renew_other_plan=True,
            ),
        )
        if not activation.reset_traffic:
            return
        # the renewal treats its reset as best effort, here it is part of the reward
        async with self._uow:
            is_reset = await self._activations.is_traffic_reset(activation.reward_key)
        if not is_reset:
            await self._reset_subscription_traffic_use_case.system(renewed.id)

    async def _grant_addon(self, activation: DeviceActivationDto) -> None:
        async with self._uow:
            promo = await self._promocode_repository.get_by_id(activation.promocode_id)
        granted = await self._grant_addon_use_case.system(
            GrantAddOnDto(
                subscription_id=self._target_id(activation),
                addon_id=promo.reward_addon_id,
                addon_type=AddOnType(activation.reward_type.value),
                amount=activation.reward,
                idempotency_key=activation.reward_key,
            )
        )
        if granted.status is SubscriptionStatus.DELETED:
            raise NotFoundError(
                f"Subscription '{granted.id}' is gone", code=ErrorCode.SUBSCRIPTION_NOT_FOUND
            )

    async def _grant_subscription(self, activation: DeviceActivationDto, user: UserDto) -> None:
        async with self._uow:
            promo = await self._promocode_repository.get_by_id(activation.promocode_id)
            assert promo.reward_plan_id is not None and promo.reward_duration_days is not None
            plan = await self._plan_repository.get_by_id(promo.reward_plan_id)
        await self._purchase_subscription_use_case(
            user,
            PurchaseSubscriptionDto(
                user_id=user.id,
                plan_snapshot=PlanSnapshot.from_plan(
                    plan,
                    price_paid=ZERO_AMOUNT,
                    currency=Currency.USD,
                    duration_days=promo.reward_duration_days,
                ),
                duration_days=promo.reward_duration_days,
                price_paid=ZERO_AMOUNT,
                currency=Currency.USD,
                purchase_type=PurchaseType.NEW,
                idempotency_key=activation.reward_key,
                is_order=False,
                exact_days=True,
            ),
        )

    def _target_id(self, activation: DeviceActivationDto) -> int:
        # the row's reference empties when its subscription is erased
        if activation.target_subscription_id is None:
            raise NotFoundError("The subscription is gone", code=ErrorCode.SUBSCRIPTION_NOT_FOUND)
        return activation.target_subscription_id

    async def _release(self, activation: DeviceActivationDto) -> bool:
        """False when the panel may already hold the reward: the code stays spent then."""
        async with self._uow:
            if await self._activations.is_reward_started(activation.reward_key):
                return False
            await self._activations.release(activation.id)
            await self._give_trial_back(activation)
        return True

    async def _give_trial_back(self, activation: DeviceActivationDto) -> None:
        if activation.reward_type is not PromocodeRewardType.SUBSCRIPTION:
            return
        promo = await self._promocode_repository.get_by_id(activation.promocode_id)
        if promo.reward_plan_id is None:
            return
        if (await self._plan_repository.get_by_id(promo.reward_plan_id)).is_trial:
            await self._user_repository.update_fields(
                activation.user_id, UpdateUserDto(is_trial_available=True)
            )

    async def _postpone(
        self, activation: DeviceActivationDto, error: Exception, *, is_final: bool
    ) -> None:
        # the panel's own words may carry a customer's data
        reason = error.code.value if isinstance(error, AppError) else type(error).__name__
        delay: Optional[timedelta] = None
        if not is_final and activation.attempt_count <= len(_RETRY_DELAYS_S):
            delay = timedelta(seconds=_RETRY_DELAYS_S[max(activation.attempt_count, 1) - 1])
        async with self._uow:
            await self._activations.schedule_retry(activation.id, reason, delay)
        if delay is None:
            logger.error(f"Promocode activation '{activation.id}' needs a manual check: {reason}")
        else:
            logger.warning(f"Promocode activation '{activation.id}' postponed: {reason}")

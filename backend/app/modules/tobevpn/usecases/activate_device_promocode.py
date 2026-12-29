import asyncio
from typing import Final, Optional

from app.core.db.uow import UnitOfWork
from app.core.enums import PromocodeRewardType, SubscriptionStatus
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from app.core.ports import EventPublisher
from app.modules.plans import AddOnRepository, PlanRepository
from app.modules.promocodes import (
    PLAN_LIMITED_REWARDS,
    PromocodeActivatedEvent,
    PromocodeDto,
    PromocodeRepository,
    PromocodeTargets,
    assert_available_to,
    assert_claimable,
    assert_discount_improves,
    assert_subscription_reward_grantable,
    get_usable_promocode,
)
from app.modules.subscriptions import (
    PanelTrafficUsage,
    PurchaseEligibility,
    ReferrerLookup,
    SubscriptionDto,
    SubscriptionRepository,
)
from app.modules.tobevpn.activation_repository import PromocodeActivationRepository
from app.modules.tobevpn.dto import (
    ActivateDevicePromocodeDto,
    CreateDeviceActivationDto,
    DeviceActivationDto,
    PromocodeFlagsDto,
)
from app.modules.tobevpn.exceptions import (
    ActivationRequestConflictError,
    PromocodePendingError,
    PromocodeRefusedError,
)
from app.modules.tobevpn.promocode_settlement import ACTIVATION_LEASE, PromocodeSettlement
from app.modules.tobevpn.repository import DevicePromocodeRepository, DeviceSubscriptionRepository
from app.modules.transactions import TransactionRepository
from app.modules.users import UpdateUserDto, UserDto, UserRepository

# the apps hang up after 8 seconds; the worker finishes what didn't fit
_ANSWER_TIMEOUT_S: Final[float] = 7.0
_MIN_ATTEMPT_S: Final[float] = 1.0


def _refused(message: str, code: ErrorCode = ErrorCode.PROMOCODE_NOT_AVAILABLE) -> ValidationError:
    return ValidationError(message, code=code)


class ActivateDevicePromocodeUseCase:
    """An app repeats a request it got no answer to with the same request_id: the
    reward is given once, whichever attempt or process gets to it."""

    def __init__(
        self,
        activations: PromocodeActivationRepository,
        settlement: PromocodeSettlement,
        device_promocodes: DevicePromocodeRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        promocode_repository: PromocodeRepository,
        subscription_repository: SubscriptionRepository,
        plan_repository: PlanRepository,
        addon_repository: AddOnRepository,
        transaction_repository: TransactionRepository,
        user_repository: UserRepository,
        referrer_lookup: ReferrerLookup,
        eligibility: PurchaseEligibility,
        targets: PromocodeTargets,
        usage: PanelTrafficUsage,
        event_publisher: EventPublisher,
        uow: UnitOfWork,
    ) -> None:
        self._activations = activations
        self._settlement = settlement
        self._device_promocodes = device_promocodes
        self._device_subscriptions = device_subscriptions
        self._promocode_repository = promocode_repository
        self._subscription_repository = subscription_repository
        self._plan_repository = plan_repository
        self._addon_repository = addon_repository
        self._transaction_repository = transaction_repository
        self._user_repository = user_repository
        self._referrer_lookup = referrer_lookup
        self._eligibility = eligibility
        self._targets = targets
        self._usage = usage
        self._event_publisher = event_publisher
        self._uow = uow

    async def execute(self, data: ActivateDevicePromocodeDto) -> Optional[DeviceActivationDto]:
        """None when no customer stands behind the device."""
        deadline = asyncio.get_running_loop().time() + _ANSWER_TIMEOUT_S
        async with self._uow:
            user_id = await self._device_promocodes.find_user_id(data.telegram_id)
            user = await self._user_repository.find_by_id(user_id) if user_id is not None else None
            activation = await self._activations.find(data.request_id)
        if user is None:
            return None

        is_reserved = False
        if activation is None:
            activation, is_reserved = await self._try_reserve(user, data, deadline)
        if not is_reserved:
            activation = await self._take_over(activation, user, data)
        if activation.is_applied:
            return activation
        left = deadline - asyncio.get_running_loop().time()
        await self._settlement.settle(activation, user, timeout_s=max(left, _MIN_ATTEMPT_S))
        return activation

    async def _take_over(
        self, activation: DeviceActivationDto, user: UserDto, data: ActivateDevicePromocodeDto
    ) -> DeviceActivationDto:
        if activation.user_id != user.id or activation.code.upper() != data.code.strip().upper():
            raise ActivationRequestConflictError
        if activation.is_applied:
            return activation
        if not activation.is_unfinished:
            raise PromocodeRefusedError
        async with self._uow:
            claimed = await self._activations.claim(activation.id, lease=ACTIVATION_LEASE)
        if claimed is None:
            # another attempt is running, or the old service holds the reservation
            raise PromocodePendingError
        return claimed

    async def _try_reserve(
        self, user: UserDto, data: ActivateDevicePromocodeDto, deadline: float
    ) -> tuple[DeviceActivationDto, bool]:
        try:
            async with asyncio.timeout_at(deadline):
                return await self._reserve(user, data)
        except (ValidationError, NotFoundError, PermissionDeniedError) as error:
            raise PromocodeRefusedError(error.code) from error
        except TimeoutError as error:
            raise PromocodePendingError from error

    async def _reserve(
        self, user: UserDto, data: ActivateDevicePromocodeDto
    ) -> tuple[DeviceActivationDto, bool]:
        """The activation and whether it was reserved here, not by a parallel request."""
        async with self._uow:
            promo = await get_usable_promocode(self._promocode_repository, data.code)
            flags = await self._activations.find_flags(promo.id)
            await assert_available_to(
                promo,
                user,
                self._subscription_repository,
                self._referrer_lookup,
                self._transaction_repository,
            )
        target = await self._pick_target(user, promo, flags)
        reservation = await self._describe(user, promo, flags, target, data)

        async with self._uow:
            await self._activations.lock_request(data.request_id)
            existing = await self._activations.find(data.request_id)
            if existing is not None:
                return existing, False
            promo = await assert_claimable(self._promocode_repository, promo.id, user.id)
            customer = await self._user_repository.find_live_for_update(user.id)
            if customer is None or customer.is_blocked:
                raise _refused("The customer is blocked or gone")
            if await self._activations.has_unresolved(user.id):
                raise _refused("Another activation of this customer isn't finished")
            assert_discount_improves(promo, customer)
            await self._spend_trial(customer, promo)
            if not await self._set_discount(customer, promo):
                return await self._activations.create(reservation, lease=ACTIVATION_LEASE), True
            activation = await self._activations.create(reservation, lease=None)
            await self._event_publisher.publish(
                PromocodeActivatedEvent(
                    user=customer, promocode_id=promo.id, reward_type=promo.reward_type
                )
            )
            return activation, True

    async def _spend_trial(self, customer: UserDto, promo: PromocodeDto) -> None:
        """One trial per customer, whether from the button or a promocode."""
        if promo.reward_plan_id is None:
            return
        plan = await self._plan_repository.get_by_id(promo.reward_plan_id)
        if plan.is_trial and not await self._user_repository.spend_trial(customer.id):
            raise _refused("The customer has used the trial", ErrorCode.TRIAL_NOT_AVAILABLE)

    async def _pick_target(
        self, user: UserDto, promo: PromocodeDto, flags: PromocodeFlagsDto
    ) -> Optional[SubscriptionDto]:
        if promo.reward_type not in PLAN_LIMITED_REWARDS:
            return None
        async with self._uow:
            current = await self._device_subscriptions.find_current(user.id)
            if current is None:
                raise _refused(
                    "No subscription to give the reward to", ErrorCode.TARGET_SUBSCRIPTION_REQUIRED
                )
            target = await self._subscription_repository.get_by_id(current.id)
        if target.is_trial:
            is_taken = self._trial_takes(promo, flags, target)
        else:
            is_taken = await self._targets.takes_reward(promo, target)
        if not is_taken:
            await self._assert_usage_known(target, flags)
            raise _refused(
                "The reward is of no use to this subscription",
                ErrorCode.TARGET_SUBSCRIPTION_NOT_ACTIVE,
            )
        if self._is_unlimited(promo, target):
            raise _refused(
                "There is nothing to add to an unlimited subscription",
                ErrorCode.SUBSCRIPTION_UNLIMITED,
            )
        if not await self._targets.plan_accepts(promo, target):
            raise _refused(
                "Not valid for the subscription's plan", ErrorCode.PROMOCODE_PLAN_NOT_ALLOWED
            )
        return target

    def _trial_takes(
        self, promo: PromocodeDto, flags: PromocodeFlagsDto, trial: SubscriptionDto
    ) -> bool:
        """The apps always let a code prolong a trial, unlike the bot; never a yearly gift."""
        if promo.reward_type is not PromocodeRewardType.DURATION or flags.is_yearly:
            return False
        status = trial.customer_status
        return status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED) or (
            status is SubscriptionStatus.LIMITED and flags.reset_traffic
        )

    async def _assert_usage_known(self, target: SubscriptionDto, flags: PromocodeFlagsDto) -> None:
        """A silent panel makes a lapsed subscription look useless to the reward: that is
        no reason to call the code invalid."""
        if (
            not target.is_trial
            and not flags.reset_traffic
            and target.customer_status in (SubscriptionStatus.EXPIRED, SubscriptionStatus.LIMITED)
            and await self._usage.used_traffic(target) is None
        ):
            raise PromocodePendingError

    def _is_unlimited(self, promo: PromocodeDto, target: SubscriptionDto) -> bool:
        if promo.reward_type is PromocodeRewardType.TRAFFIC:
            return target.traffic_limit == 0
        if promo.reward_type is PromocodeRewardType.DEVICES:
            return target.device_limit == 0
        return target.is_unlimited

    async def _describe(
        self,
        user: UserDto,
        promo: PromocodeDto,
        flags: PromocodeFlagsDto,
        target: Optional[SubscriptionDto],
        data: ActivateDevicePromocodeDto,
    ) -> CreateDeviceActivationDto:
        reward = promo.reward
        plan_snapshot: Optional[dict[str, object]] = None
        if promo.reward_type is PromocodeRewardType.SUBSCRIPTION:
            plan = await assert_subscription_reward_grantable(
                promo,
                user,
                self._plan_repository,
                self._eligibility,
                await self._eligibility.known_squads(),
            )
            plan_snapshot = {"name": plan.name, "duration": promo.reward_duration_days}
        elif promo.reward_addon_id is not None:
            async with self._uow:
                reward = (await self._addon_repository.get_by_id(promo.reward_addon_id)).amount
        if promo.reward_type in PLAN_LIMITED_REWARDS and not reward:
            raise _refused("The code names no reward")
        return CreateDeviceActivationDto(
            promocode_id=promo.id,
            user_id=user.id,
            request_id=data.request_id,
            code=promo.code,
            reward_type=promo.reward_type,
            reward=reward,
            plan_snapshot=plan_snapshot,
            reset_traffic=(
                flags.reset_traffic and promo.reward_type is PromocodeRewardType.DURATION
            ),
            target_subscription_id=target.id if target is not None else None,
        )

    async def _set_discount(self, user: UserDto, promo: PromocodeDto) -> bool:
        """False when the reward isn't a discount."""
        if promo.reward_type is PromocodeRewardType.PERSONAL_DISCOUNT:
            update = UpdateUserDto(
                personal_discount=promo.reward, personal_discount_promocode_id=promo.id
            )
        elif promo.reward_type is PromocodeRewardType.PURCHASE_DISCOUNT:
            update = UpdateUserDto(
                purchase_discount=promo.reward, purchase_discount_promocode_id=promo.id
            )
        else:
            return False
        if promo.reward:
            await self._user_repository.update_fields(user.id, update)
        return True

from dataclasses import dataclass

from loguru import logger

from src.application.common import Interactor
from src.application.common.dao import PromocodeDao, SubscriptionDao, UserDao
from src.application.common.policy import Permission
from src.application.dto import PromocodeDto, SubscriptionDto, UserDto
from src.core.constants import UNLIMITED_EXPIRE_YEAR
from src.core.enums import PromocodeAvailability, PromocodeRewardType, SubscriptionStatus
from src.core.exceptions import (
    PromocodeAlreadyActivatedError,
    PromocodeExpiredError,
    PromocodeNotAvailableError,
    PromocodeNotFoundError,
)
from src.core.utils.time import datetime_now

SUBSCRIPTION_REQUIRED_REWARDS = frozenset(
    {
        PromocodeRewardType.DURATION,
        PromocodeRewardType.TRAFFIC,
        PromocodeRewardType.DEVICES,
    }
)


@dataclass(frozen=True)
class ValidatePromocodeDto:
    code: str
    user: UserDto


class ValidatePromocode(Interactor[ValidatePromocodeDto, PromocodeDto]):
    required_permission = Permission.PUBLIC

    def __init__(
        self,
        promocode_dao: PromocodeDao,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
    ) -> None:
        self.promocode_dao = promocode_dao
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao

    async def _execute(self, actor: UserDto, data: ValidatePromocodeDto) -> PromocodeDto:
        user = data.user
        code = data.code.strip().upper()

        promo = await self.promocode_dao.get_by_code(code)

        if not promo or not promo.is_active or promo.deleted_at is not None:
            logger.info(f"{actor.log} Promocode '{code}' not found or inactive")
            raise PromocodeNotFoundError(f"Promocode '{code}' not found")

        assert promo.id is not None

        is_yearly_reward = promo.yearly_reward_key is not None
        await self._check_yearly_reward_grant(user, promo)

        if promo.expires_at is not None and datetime_now() >= promo.expires_at:
            logger.info(f"{actor.log} Promocode '{code}' expired")
            raise PromocodeExpiredError("Promocode has expired")

        if promo.max_activations is not None:
            count = await self.promocode_dao.get_activations_count(promo.id)
            if count >= promo.max_activations:
                logger.info(f"{actor.log} Promocode '{code}' max activations reached")
                raise PromocodeNotAvailableError("Promocode activation limit reached")

        if not promo.is_reusable or is_yearly_reward:
            existing = await self.promocode_dao.get_activation_by_user(promo.id, user.id)
            if existing:
                logger.info(f"{actor.log} Promocode '{code}' already activated by user")
                raise PromocodeAlreadyActivatedError("Promocode already activated")

        if promo.reward_type in SUBSCRIPTION_REQUIRED_REWARDS:
            current = await self.subscription_dao.get_current(user.id)
            if (
                current is None
                or (is_yearly_reward and current.is_trial)
                or not self._can_apply_to_subscription(
                    promo.reward_type,
                    current,
                    reset_traffic=promo.reset_traffic,
                )
            ):
                logger.info(f"{actor.log} Promocode '{code}' requires an eligible subscription")
                raise PromocodeNotAvailableError(
                    "Eligible subscription required for this promocode"
                )
            if self._is_resource_unlimited(promo.reward_type, current):
                logger.info(f"{actor.log} Promocode '{code}' resource already unlimited")
                raise PromocodeNotAvailableError("Resource is already unlimited")

        await self._check_availability(actor, user, promo)

        logger.info(f"{actor.log} Promocode '{code}' is valid for user")
        return promo

    async def _check_yearly_reward_grant(self, user: UserDto, promo: PromocodeDto) -> None:
        if promo.yearly_reward_key is not None and (
            user.is_blocked
            or not await self.promocode_dao.has_yearly_reward_grant(user.id, promo.id)
        ):
            raise PromocodeNotAvailableError("Yearly reward was not issued to this user")

    @staticmethod
    def _can_apply_to_subscription(
        reward_type: PromocodeRewardType,
        subscription: SubscriptionDto,
        *,
        reset_traffic: bool = False,
    ) -> bool:
        if reward_type == PromocodeRewardType.DURATION:
            if subscription.status == SubscriptionStatus.LIMITED:
                return reset_traffic
            return subscription.status in {
                SubscriptionStatus.ACTIVE,
                SubscriptionStatus.EXPIRED,
            }
        return subscription.is_active

    @staticmethod
    def _is_resource_unlimited(
        reward_type: PromocodeRewardType, subscription: SubscriptionDto
    ) -> bool:
        match reward_type:
            case PromocodeRewardType.DURATION:
                return subscription.expire_at.year == UNLIMITED_EXPIRE_YEAR
            case PromocodeRewardType.TRAFFIC:
                return subscription.traffic_limit == 0
            case PromocodeRewardType.DEVICES:
                return subscription.device_limit == 0
            case _:
                return False

    async def _check_availability(self, actor: UserDto, user: UserDto, promo: PromocodeDto) -> None:
        match promo.availability:
            case PromocodeAvailability.ALL:
                return
            case PromocodeAvailability.NEW:
                if await self.user_dao.has_any_subscription(user.id, include_trial=False):
                    raise PromocodeNotAvailableError("Promocode is for new users only")
            case PromocodeAvailability.EXISTING:
                if not await self._existing_customer(user, promo):
                    raise PromocodeNotAvailableError("Promocode is for existing users only")
            case PromocodeAvailability.INVITED:
                if not await self.user_dao.is_invited_user(user.id):
                    raise PromocodeNotAvailableError("Promocode is for invited users only")
            case _:
                await self._check_audience(user, promo)

    async def _check_audience(self, user: UserDto, promo: PromocodeDto) -> None:
        if promo.availability == PromocodeAvailability.ALLOWED:
            if user.id not in promo.allowed_user_ids:
                raise PromocodeNotAvailableError("User outside the audience")
        elif promo.availability == PromocodeAvailability.ONE_PURCHASE:
            if await self.promocode_dao.paid_purchases(user.id) != 1:
                raise PromocodeNotAvailableError("Exactly one purchase required")
        else:
            raise PromocodeNotAvailableError("Unknown availability")

    async def _existing_customer(self, user: UserDto, promo: PromocodeDto) -> bool:
        if promo.prior_customers_only:
            return bool(
                promo.created_at
                and await self.promocode_dao.prior_customer(user.id, promo.created_at)
            )
        return await self.user_dao.has_any_subscription(user.id, include_trial=False)

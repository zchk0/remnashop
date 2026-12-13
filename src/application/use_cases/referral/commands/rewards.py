from dataclasses import dataclass

from loguru import logger

from src.application.common import EventPublisher, Interactor
from src.application.common.dao import ReferralDao, SettingsDao, SubscriptionDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import ReferralRewardDto, TransactionDto, UserDto
from src.application.events import ReferralRewardFailedEvent, ReferralRewardReceivedEvent
from src.application.use_cases.referral.queries.calculations import (
    CalculateReferralReward,
    CalculateReferralRewardDto,
)
from src.application.use_cases.subscription.commands.management import (
    AddSubscriptionDuration,
    AddSubscriptionDurationDto,
)
from src.core.enums import PurchaseType, ReferralLevel, ReferralRewardType, TransactionStatus


@dataclass(frozen=True)
class GiveReferrerRewardDto:
    user_id: int
    reward: ReferralRewardDto
    referred_name: str
    is_invitation: bool = False


class GiveReferrerReward(Interactor[GiveReferrerRewardDto, None]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        referral_dao: ReferralDao,
        event_publisher: EventPublisher,
        add_subscription_duration: AddSubscriptionDuration,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.referral_dao = referral_dao
        self.event_publisher = event_publisher
        self.add_subscription_duration = add_subscription_duration

    async def _execute(self, actor: UserDto, data: GiveReferrerRewardDto) -> None:
        reward = data.reward
        if reward.banked and reward.is_issued:
            recipient = await self.user_dao.get_by_id(data.user_id)
            if recipient:
                await self.event_publisher.publish(
                    ReferralRewardReceivedEvent(
                        user=recipient,
                        name=data.referred_name,
                        value=reward.amount,
                        reward_type=reward.type,
                        is_invitation=data.is_invitation,
                        banked=True,
                    )
                )
            return
        if reward.is_issued:
            return

        user = await self.user_dao.get_by_id(data.user_id)
        if not user:
            logger.warning(f"{actor.log} User '{data.user_id}' not found, unable to apply reward")
            return

        logger.info(
            f"{actor.log} Start applying reward of '{reward.amount}' "
            f"'{reward.type}' to user '{user.remna_name}'"
        )
        if reward.type == ReferralRewardType.EXTRA_DAYS:
            subscription = await self.subscription_dao.get_current(user.id)

            if not subscription or (subscription.is_trial and not data.is_invitation):
                logger.warning(
                    f"{actor.log} Current subscription not found "
                    f"for user '{user.remna_name}', unable to add days"
                )

                event_failed = ReferralRewardFailedEvent(
                    user=user,
                    name=data.referred_name,
                    value=reward.amount,
                    reward_type=reward.type,
                    is_invitation=data.is_invitation,
                )

                await self.event_publisher.publish(event_failed)
                return

            logger.info(
                f"{actor.log} Current subscription found for user '{user.remna_name}', "
                f"expire date '{subscription.expire_at}'"
            )

            await self.add_subscription_duration.system(
                AddSubscriptionDurationDto(
                    user_id=user.id,
                    days=reward.amount,
                ),
            )

        elif reward.type != ReferralRewardType.POINTS:
            raise ValueError(
                f"Failed to apply reward: unknown type '{reward.type}' for user '{user.remna_name}'"
            )

        # Mark issued immediately after a successful grant, before any notification.
        # Days are granted through Remnawave in a separate transaction, so a crash between that
        # commit and this one can still leave is_issued=False. Tightening the order — grant →
        # mark issued → notify — minimizes that window and avoids a failed notification
        # leaving the reward looking pending.
        async with self.uow:
            if reward.type == ReferralRewardType.POINTS:
                user.points += reward.amount
                await self.user_dao.update(user)
            await self.referral_dao.mark_reward_as_issued(reward.id)
            await self.uow.commit()
        reward.is_issued = True

        event_reward = ReferralRewardReceivedEvent(
            user=user,
            name=data.referred_name,
            value=reward.amount,
            reward_type=reward.type,
            is_invitation=data.is_invitation,
        )
        await self.event_publisher.publish(event_reward)
        logger.info(f"{actor.log} Finished applying reward to user '{user.id}'")


@dataclass(frozen=True)
class AssignReferralRewardsDto:
    user: UserDto
    transaction: TransactionDto
    retry_errors: bool = False


class AssignReferralRewards(Interactor[AssignReferralRewardsDto, None]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        settings_dao: SettingsDao,
        user_dao: UserDao,
        referral_dao: ReferralDao,
        calculate_referral_reward: CalculateReferralReward,
        give_referrer_reward: GiveReferrerReward,
    ) -> None:
        self.uow = uow
        self.settings_dao = settings_dao
        self.user_dao = user_dao
        self.referral_dao = referral_dao
        self.calculate_referral_reward = calculate_referral_reward
        self.give_referrer_reward = give_referrer_reward

    async def _execute(self, actor: UserDto, data: AssignReferralRewardsDto) -> None:  # noqa: C901
        settings = await self.settings_dao.get()

        order = data.transaction
        if (
            order.user_id != data.user.id
            or order.is_test
            or order.status != TransactionStatus.COMPLETED
            or order.pricing.final_amount <= 0
            or (order.issued_by is not None and not order.paid_after_issue_at)
        ):
            return
        if not settings.referral.enable:
            logger.info("Referral system is disabled; reward assignment skipped")
            return

        if not settings.referral.accrual_strategy.rewards_payments:
            logger.info("Referral payment rewards are disabled; reward assignment skipped")
            return

        if data.transaction.plan_snapshot and data.transaction.plan_snapshot.is_trial:
            logger.info(
                f"Skip rewards: transaction '{data.transaction.id}' is a trial plan purchase"
            )
            return

        if (
            settings.referral.accrual_strategy.first_payment_only
            and data.transaction.purchase_type != PurchaseType.NEW
        ):
            logger.info(
                f"Skip rewards: transaction '{data.transaction.id}' purchase type "
                f"'{data.transaction.purchase_type}' is not NEW"
            )
            return

        referral, parent = await self.referral_dao.get_referral_chain(data.user.id)

        if not referral:
            logger.info(f"{data.user.log} not referred; reward assignment skipped")
            return

        reward_type = settings.referral.reward.type
        reward_chain = {ReferralLevel.FIRST: referral.referrer}
        referral_ids = {ReferralLevel.FIRST: referral.id}

        if parent:
            reward_chain[ReferralLevel.SECOND] = parent.referrer
            referral_ids[ReferralLevel.SECOND] = parent.id

        if parent and settings.referral.level >= ReferralLevel.THIRD:
            third, _ = await self.referral_dao.get_referral_chain(parent.referrer.id)
            if third:
                reward_chain[ReferralLevel.THIRD] = third.referrer
                referral_ids[ReferralLevel.THIRD] = third.id

        seen = {data.user.id}
        banked = settings.referral.bank_days and reward_type == ReferralRewardType.EXTRA_DAYS
        for level, referrer in reward_chain.items():
            if referrer.id in seen:
                break
            seen.add(referrer.id)
            if level > settings.referral.level:
                continue

            try:
                config_value = settings.referral.reward.config.get(level)
                if config_value is None:
                    logger.info(f"No reward config for level '{level.name}'")
                    continue

                reward_amount = await self.calculate_referral_reward.system(
                    CalculateReferralRewardDto(
                        settings=settings.referral,
                        transaction=data.transaction,
                        config_value=config_value,
                    )
                )

                if not reward_amount or reward_amount <= 0:
                    logger.warning(
                        f"Reward amount <= 0 for referrer '{referrer.remna_name}', "
                        f"level '{level.name}'"
                    )
                    continue

                async with self.uow:
                    reward = await self.referral_dao.create_reward(
                        reward=ReferralRewardDto(
                            user_id=referrer.id,
                            type=reward_type,
                            amount=reward_amount,
                            is_issued=banked,
                            banked=banked,
                            payment_id=data.transaction.payment_id,
                            payment_level=level.value,
                        ),
                        referral_id=referral_ids[level],
                    )
                    await self.uow.commit()

                if reward is None:
                    continue
                await self.give_referrer_reward.system(
                    GiveReferrerRewardDto(
                        user_id=referrer.id,
                        reward=reward,
                        referred_name=data.user.name,
                    )
                )

                logger.info(
                    f"Issued '{reward_type}' reward '{reward_amount}' for referrer "
                    f"'{referrer.remna_name}' (level '{level.name}')"
                )
            except Exception:
                if data.retry_errors:
                    raise
                logger.exception(
                    f"Failed to assign referral reward for level '{level.name}' "
                    f"to referrer '{referrer.remna_name}' — skipping this level"
                )

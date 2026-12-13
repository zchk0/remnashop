from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Optional

from loguru import logger

from src.application.common import EventPublisher, Interactor, Remnawave
from src.application.common.dao import SubscriptionDao, UserDao
from src.application.common.delivery import Outbox
from src.application.common.uow import UnitOfWork
from src.application.dto import PlanSnapshotDto, SubscriptionDto, TransactionDto, UserDto
from src.application.events import TrialActivatedEvent
from src.application.services.notice import NoticePlan, plan_details
from src.application.services.terms import leave_grace, renewal_term, term_end
from src.core.enums import PurchaseType, SubscriptionStatus
from src.core.exceptions import TrialNotAvailableError
from src.core.types import RemnaUserDto
from src.core.utils.i18n_helpers import (
    i18n_format_days,
    i18n_format_device_limit,
    i18n_format_traffic_limit,
)
from src.core.utils.panel_identity import subscription_ref
from src.core.utils.time import datetime_now


def _should_reset_traffic_on_purchase(duration: int) -> bool:
    return duration == 0 or duration >= 7


@dataclass(frozen=True)
class ActivateTrialSubscriptionDto:
    user: UserDto
    plan: PlanSnapshotDto


class ActivateTrialSubscription(Interactor[ActivateTrialSubscriptionDto, None]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
        event_publisher: EventPublisher,
        outbox: Outbox | None = None,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave
        self.event_publisher = event_publisher
        self.outbox = outbox

    async def _execute(self, actor: UserDto, data: ActivateTrialSubscriptionDto) -> None:
        user = data.user
        plan = data.plan

        if not user.is_trial_available:
            raise TrialNotAvailableError(f"Trial not available for user '{user.remna_name}'")

        logger.info(f"{actor.log} Started trial for user '{user.id}'")

        start = datetime_now()
        created_user = await self.remnawave.create_user(user, plan=plan)

        trial_subscription = SubscriptionDto(
            user_remna_id=created_user.uuid,
            panel_user_id=created_user.id,
            status=SubscriptionStatus(created_user.status),
            is_trial=True,
            free_trial=True,
            panel_created_at=getattr(created_user, "created_at", None),
            term_started_at=start,
            term_anchor_day=term_end(start, plan.duration)[1],
            traffic_limit=plan.traffic_limit,
            device_limit=plan.device_limit,
            traffic_limit_strategy=plan.traffic_limit_strategy,
            tag=plan.tag,
            internal_squads=plan.internal_squads,
            external_squad=plan.external_squad,
            expire_at=created_user.expire_at,
            url=created_user.subscription_url,
            plan_snapshot=plan,
        )

        event = trial_event(user, plan)
        async with self.uow:
            await self.subscription_dao.create(
                subscription=trial_subscription,
                user_id=user.id,
            )
            await self.user_dao.set_trial_available(user.id, False)
            if self.outbox:
                await self.outbox.stage("trial", event.event_id, user.id, plan_details(plan))
            await self.uow.commit()

        logger.debug(f"{actor.log} Created new trial subscription for user '{user.id}'")

        if self.outbox:
            await self.outbox.wake()
        else:
            await self.event_publisher.publish(event)
        logger.info(
            f"{actor.log} Trial subscription completed successfully for user '{user.remna_name}'"
        )


@dataclass(frozen=True)
class PurchaseSubscriptionDto:
    user: UserDto
    transaction: TransactionDto
    subscription: Optional[SubscriptionDto]
    before_commit: Callable[[], Awaitable[None]] | None = None


class PurchaseSubscription(Interactor[PurchaseSubscriptionDto, None]):
    required_permission = None

    def __init__(
        self,
        uow: UnitOfWork,
        user_dao: UserDao,
        subscription_dao: SubscriptionDao,
        remnawave: Remnawave,
    ) -> None:
        self.uow = uow
        self.user_dao = user_dao
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave

    async def _execute(self, actor: UserDto, data: PurchaseSubscriptionDto) -> None:  # noqa: C901
        user = data.user
        transaction = data.transaction
        subscription = data.subscription
        plan = transaction.plan_snapshot
        purchase_type = transaction.purchase_type
        quote = transaction.pricing
        consume = bool(
            user.purchase_discount
            and (
                quote.discount_source == "legacy"
                or quote.discount_source == "purchase"
                and quote.discount_percent == user.purchase_discount
            )
        )
        has_trial = subscription.is_trial if subscription else False

        if not user or not plan:
            raise ValueError(f"User or plan not found for transaction '{transaction.id}'")

        async with self.uow:
            if subscription:
                subscription = await self.subscription_dao.lock_owned(user.id, subscription.id)
                if subscription is None:
                    raise ValueError("Subscription replaced while processing payment")
                has_trial = subscription.is_trial
            now = datetime_now()
            transaction.term_started_at = now
            end, anchor = term_end(now, plan.duration)
            transaction.added_days = round((end - now) / timedelta(days=1)) if plan.duration else 0
            self._validate_additional(user, subscription, plan, purchase_type)
            reset_traffic = _should_reset_traffic_on_purchase(plan.duration)
            logger.info(f"{actor.log} Started {purchase_type} for user {user.id}")
            # 1. NEW PURCHASE (NOT TRIAL)

            if purchase_type == PurchaseType.NEW and not has_trial:
                if plan.additional:
                    created_user = await self.remnawave.create_user(
                        user, plan=plan, short_uuid=plan.panel_key
                    )
                else:
                    created_user = await self.remnawave.create_user(user, plan=plan)
                new_sub = self._build_subscription_dto(created_user, plan)
                new_sub.term_started_at, new_sub.term_anchor_day = now, anchor

                issued = await self.subscription_dao.create(
                    subscription=new_sub,
                    user_id=user.id,
                )
                transaction.issued_subscription_id = issued.id
                await self.user_dao.set_trial_available(user.id, False)
                if consume:
                    user.purchase_discount = 0
                    await self.user_dao.update(user)

                logger.debug(f"{actor.log} Created new subscription for user '{user.id}'")

            # 2. RENEW (NOT TRIAL)
            elif purchase_type == PurchaseType.RENEW and not has_trial:
                if not subscription:
                    raise ValueError(
                        f"No subscription found for renewal for user '{user.remna_name}'"
                    )

                start, end, anchor = renewal_term(
                    subscription, now, plan.duration, paid=not transaction.pricing.is_free
                )
                leave_grace(subscription)
                subscription.term_started_at = start
                subscription.term_anchor_day = anchor
                subscription.expire_at = end
                transaction.term_started_at = start
                transaction.added_days = (
                    round((end - start) / timedelta(days=1)) if plan.duration else 0
                )
                transaction.issued_subscription_id = subscription.id
                subscription.device_limit = plan.device_limit and plan.device_limit + (
                    subscription.addon_devices or 0
                )
                subscription.traffic_limit = plan.traffic_limit and plan.traffic_limit + (
                    subscription.addon_traffic or 0
                )
                subscription.traffic_limit_strategy = plan.traffic_limit_strategy
                subscription.tag = plan.tag
                subscription.internal_squads = plan.internal_squads
                subscription.external_squad = plan.external_squad

                await self.remnawave.update_user_subscription(
                    uuid=subscription_ref(subscription),
                    subscription=subscription,
                    reset_traffic=reset_traffic,
                )

                subscription.plan_snapshot = plan
                await self.subscription_dao.update(subscription)
                if consume:
                    user.purchase_discount = 0
                    await self.user_dao.update(user)
                logger.debug(f"{actor.log} Renewed subscription for user '{user.id}'")

            # 3. CHANGE OR CONVERT FROM TRIAL
            elif purchase_type == PurchaseType.CHANGE or has_trial:
                if not subscription:
                    raise ValueError(
                        f"No subscription found for change for user '{user.remna_name}'"
                    )

                if quote.credit_from and subscription.id != quote.credit_from:
                    raise ValueError("Credited subscription already replaced")
                if quote.credit_days:
                    target = replace(
                        subscription,
                        expire_at=end + timedelta(days=quote.credit_days),
                        status=SubscriptionStatus.ACTIVE,
                        traffic_limit=plan.traffic_limit,
                        device_limit=plan.device_limit,
                        traffic_limit_strategy=plan.traffic_limit_strategy,
                        tag=plan.tag,
                        internal_squads=plan.internal_squads,
                        external_squad=plan.external_squad,
                        plan_snapshot=plan,
                    )
                    updated_user = await self.remnawave.update_user_subscription(
                        uuid=subscription_ref(subscription),
                        subscription=target,
                        reset_traffic=reset_traffic,
                    )
                    anchor = None
                else:
                    updated_user = await self.remnawave.update_user_subscription(
                        uuid=subscription_ref(subscription), plan=plan, reset_traffic=reset_traffic
                    )

                await self.subscription_dao.update_status(
                    subscription_id=subscription.id,
                    status=SubscriptionStatus.DELETED,
                )
                new_sub = self._build_subscription_dto(updated_user, plan)
                new_sub.term_started_at, new_sub.term_anchor_day = now, anchor
                issued = await self.subscription_dao.create(
                    subscription=new_sub,
                    user_id=user.id,
                )
                transaction.issued_subscription_id = issued.id

                if consume:
                    user.purchase_discount = 0
                    await self.user_dao.update(user)
                logger.debug(f"{actor.log} Changed subscription for user '{user.id}'")

            else:
                raise ValueError(
                    f"Unknown purchase type '{purchase_type}' for user '{user.remna_name}'"
                )

            if data.before_commit:
                await data.before_commit()
            await self.uow.commit()

        logger.info(f"{actor.log} Purchase subscription completed for user '{user.id}'")

    @staticmethod
    def _validate_additional(
        user: UserDto,
        subscription: SubscriptionDto | None,
        plan: PlanSnapshotDto,
        purchase_type: PurchaseType,
    ) -> None:
        if plan.additional:
            if (
                not subscription
                or subscription.user_id != user.id
                or subscription.is_trial
                or plan.is_trial
            ):
                raise ValueError("Invalid owner or trial for additional subscription")
            if purchase_type == PurchaseType.NEW:
                if not plan.panel_key or plan.renewal_id or subscription.plan_snapshot.additional:
                    raise ValueError("Invalid additional order")
            elif (
                purchase_type != PurchaseType.RENEW
                or subscription.id != plan.renewal_id
                or subscription.status == SubscriptionStatus.DELETED
                or subscription.is_unlimited
                or not subscription.plan_snapshot.additional
                or subscription.plan_snapshot.id != plan.id
                or subscription.plan_snapshot.panel_key != plan.panel_key
            ):
                raise ValueError("Invalid additional renewal target")

    def _build_subscription_dto(
        self,
        remna_user: RemnaUserDto,
        plan: PlanSnapshotDto,
    ) -> SubscriptionDto:
        return SubscriptionDto(
            user_remna_id=remna_user.uuid,
            panel_user_id=remna_user.id,
            status=SubscriptionStatus(remna_user.status),
            is_trial=plan.is_trial,
            free_trial=False if plan.is_trial else None,
            panel_created_at=getattr(remna_user, "created_at", None),
            traffic_limit=plan.traffic_limit,
            device_limit=plan.device_limit,
            traffic_limit_strategy=plan.traffic_limit_strategy,
            tag=plan.tag,
            internal_squads=plan.internal_squads,
            external_squad=plan.external_squad,
            expire_at=remna_user.expire_at,
            url=remna_user.subscription_url,
            plan_snapshot=plan,
        )


def trial_event(user: UserDto, plan: PlanSnapshotDto | NoticePlan) -> TrialActivatedEvent:
    return TrialActivatedEvent(
        user_id=user.id,
        telegram_id=user.telegram_id,
        username=user.username,
        name=user.name,
        email=user.email,
        plan_name=(plan.name, {}),
        plan_type=plan.type,
        plan_traffic_limit=i18n_format_traffic_limit(plan.traffic_limit),
        plan_device_limit=i18n_format_device_limit(plan.device_limit),
        plan_duration=i18n_format_days(plan.duration),
    )

from dataclasses import replace
from uuid import UUID

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import TransactionDao, UserDao
from src.application.common.delivery import Delivery
from src.application.services.blacklist import BlacklistSubscriptions
from src.application.services.notice import NoticePlan
from src.application.use_cases.gateways.commands.payment import ProcessPayment, purchase_event
from src.application.use_cases.referral.commands.rewards import (
    AssignReferralRewards,
    AssignReferralRewardsDto,
)
from src.application.use_cases.subscription.commands.purchase import trial_event
from src.core.enums import TransactionStatus
from src.infrastructure.database.dao.outbox import PostgresOutbox
from src.infrastructure.database.models import ReferralReward
from src.infrastructure.services.notification import NotificationService


class DeliveryWorker:
    def __init__(
        self,
        session: AsyncSession,
        outbox: PostgresOutbox,
        users: UserDao,
        orders: TransactionDao,
        payments: ProcessPayment,
        rewards: AssignReferralRewards,
        notifications: NotificationService,
        blacklist: BlacklistSubscriptions,
    ) -> None:
        self.session = session
        self.outbox = outbox
        self.users = users
        self.orders = orders
        self.payments = payments
        self.rewards = rewards
        self.notifications = notifications
        self.blacklist = blacklist

    async def sweep(self) -> None:
        due = await self.outbox.due()
        await self.session.commit()
        for kind, source in due:
            try:
                await self.run(kind, source)
            except Exception:
                await self.session.rollback()
                logger.exception(f"Could not process {kind} delivery {source}")

    async def run(self, kind: str, source: UUID) -> None:
        if kind == "issue":
            await self.payments.recover_issue(source)
            return
        job = await self.outbox.claim(kind, source)
        await self.session.commit()
        if job is None:
            return
        try:
            status = await self._deliver(job)
        except Exception as exc:
            await self.session.rollback()
            logger.warning(
                f"Delivery {kind}/{source} attempt {job.attempt} failed: {type(exc).__name__}"
            )
            await self.outbox.finish(job, "pending", type(exc).__name__)
        else:
            await self.outbox.finish(job, status)
        await self.session.commit()

    async def _deliver(self, job: Delivery) -> str:
        if job.kind == "blacklist":
            return await self.blacklist.apply(job)
        user = await self.users.get_by_id(job.user_id)
        if user is None:
            return "skipped"
        if job.kind == "trial":
            trial = trial_event(user, NoticePlan.load(job.payload))
            await self.notifications.deliver_system_event(
                replace(trial, event_id=job.source_id, occurred_at=job.created_at)
            )
            return "done"
        order = await self.orders.get_by_payment_id(job.source_id)
        if (
            not order
            or order.user_id != user.id
            or order.status != TransactionStatus.COMPLETED
            or not order.fulfilled_at
            or order.issued_by is not None
            or order.is_test
        ):
            return "skipped"
        if job.kind == "purchase":
            previous = NoticePlan.load(job.payload) if job.payload else None
            event = purchase_event(user, order, previous)
            await self.notifications.deliver_system_event(
                replace(event, occurred_at=job.created_at)
            )
        elif job.kind == "rewards":
            await self.rewards.system(AssignReferralRewardsDto(user, order, retry_errors=True))
            # An interrupted external grant might have reached the panel. Never blindly
            # credit it again. Completed levels are protected by the unique keys in 0072.
            unresolved = await self.session.scalar(
                select(ReferralReward.id)
                .where(
                    ReferralReward.payment_id == order.payment_id,
                    ReferralReward.is_issued.is_(False),
                )
                .limit(1)
            )
            if unresolved:
                return "review"
        else:
            return "review"
        return "done"

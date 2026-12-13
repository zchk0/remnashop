from datetime import datetime

from sqlalchemy import Numeric, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.dto.statistics import UserYearlyStatsDto
from src.core.enums import (
    Currency,
    PromocodeActivationStatus,
    PurchaseType,
    ReferralRewardType,
    TransactionStatus,
)
from src.infrastructure.database.models import (
    ChannelClaim,
    PromocodeActivation,
    Referral,
    ReferralReward,
    Transaction,
)


class UserStatisticsDaoImpl(UserStatisticsDao):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_yearly_stats(
        self, user_id: int, start: datetime, end: datetime
    ) -> UserYearlyStatsDto:
        amount = Transaction.pricing["final_amount"].as_string().cast(Numeric)
        paid_in_period = (
            Transaction.status == TransactionStatus.COMPLETED,
            or_(Transaction.issued_by.is_(None), Transaction.paid_after_issue_at.is_not(None)),
            Transaction.is_test.is_(False),
            Transaction.created_at >= start,
            Transaction.created_at < end,
            amount > 0,
        )

        invite_count = func.count(Referral.id)
        # referrer_id is the direct inviter even when the referral has a second-level reward.
        ranking = (
            select(
                Referral.referrer_id,
                invite_count.label("invited_count"),
                func.rank().over(order_by=invite_count.desc()).label("referral_rank"),
            )
            .where(
                Referral.detached_at.is_(None),
                Referral.created_at >= start,
                Referral.created_at < end,
            )
            .group_by(Referral.referrer_id)
            .subquery()
        )
        purchase_by_invitee = (
            select(Transaction.id)
            .where(Transaction.user_id == Referral.referred_id, *paid_in_period)
            .exists()
        )
        paying_invitees = (
            select(func.count(Referral.id))
            .where(
                Referral.referrer_id == user_id,
                Referral.detached_at.is_(None),
                Referral.created_at < end,
                purchase_by_invitee,
            )
            .scalar_subquery()
        )
        rewards = (
            select(
                func.sum(ReferralReward.amount)
                .filter(ReferralReward.type == ReferralRewardType.EXTRA_DAYS)
                .label("days"),
                func.sum(ReferralReward.amount)
                .filter(ReferralReward.type == ReferralRewardType.POINTS)
                .label("points"),
            )
            .where(
                ReferralReward.user_id == user_id,
                ReferralReward.is_issued.is_(True),
                ReferralReward.updated_at >= start,
                ReferralReward.updated_at < end,
            )
            .subquery()
        )
        applied_promocodes = (
            select(func.count(PromocodeActivation.id))
            .where(
                PromocodeActivation.user_id == user_id,
                PromocodeActivation.status == PromocodeActivationStatus.APPLIED,
                PromocodeActivation.activated_at >= start,
                PromocodeActivation.activated_at < end,
            )
            .scalar_subquery()
        )
        completed_tasks = (
            select(func.count(ChannelClaim.id))
            .where(
                ChannelClaim.user_id == user_id,
                ChannelClaim.status == "completed",
                ChannelClaim.completed_at >= start,
                ChannelClaim.completed_at < end,
            )
            .scalar_subquery()
        )
        activity = (
            await self.session.execute(
                select(
                    ranking.c.invited_count,
                    ranking.c.referral_rank,
                    paying_invitees,
                    rewards.c.days,
                    rewards.c.points,
                    applied_promocodes,
                    completed_tasks,
                )
                .select_from(rewards)
                .outerjoin(ranking, ranking.c.referrer_id == user_id)
            )
        ).one()

        payments = (
            await self.session.execute(
                select(
                    Transaction.currency,
                    func.sum(amount),
                    func.count().filter(Transaction.purchase_type != PurchaseType.RENEW),
                    func.count().filter(Transaction.purchase_type == PurchaseType.RENEW),
                )
                .where(Transaction.user_id == user_id, *paid_in_period)
                .group_by(Transaction.currency)
                .order_by(Transaction.currency)
            )
        ).all()

        return UserYearlyStatsDto(
            invited_count=activity[0] or 0,
            referral_rank=activity[1],
            invited_with_purchase_count=activity[2],
            referral_bonus_days=activity[3] or 0,
            referral_bonus_points=activity[4] or 0,
            applied_promocode_count=activity[5],
            completed_task_count=activity[6],
            purchase_count=sum(purchases for _, _, purchases, _ in payments),
            renewal_count=sum(renewals for _, _, _, renewals in payments),
            spent_by_currency={Currency(currency): total for currency, total, _, _ in payments},
        )

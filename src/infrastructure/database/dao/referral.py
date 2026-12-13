from typing import Optional, cast

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import and_, case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.application.common.dao import ReferralDao
from src.application.dto import (
    ReferralDto,
    ReferralRewardDto,
    ReferralStatisticsDto,
    UserReferralStatsDto,
)
from src.core.enums import ReferralRewardType
from src.infrastructure.database.dao.transaction import PAID_PURCHASE
from src.infrastructure.database.models import Referral, ReferralReward, Transaction
from src.infrastructure.database.models.referral import BonusWithdrawal
from src.infrastructure.database.models.user import User


class ReferralDaoImpl(ReferralDao):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
        redis: Redis,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort
        self.redis = redis

        self._convert_to_referral_dto = self.conversion_retort.get_converter(Referral, ReferralDto)
        self._convert_to_referral_list = self.conversion_retort.get_converter(
            list[Referral],
            list[ReferralDto],
        )
        self._convert_to_reward_dto = self.conversion_retort.get_converter(
            ReferralReward,
            ReferralRewardDto,
        )
        self._convert_to_reward_list = self.conversion_retort.get_converter(
            list[ReferralReward],
            list[ReferralRewardDto],
        )

    async def previously_invited(self, child: int) -> bool:
        return bool(
            await self.session.scalar(
                select(Referral.id).where(Referral.referred_id == child).limit(1)
            )
        )

    async def lock_tree(self) -> None:
        # Mutations only. Prevent two simultaneous links A -> B and B -> A.
        await self.session.execute(text("SELECT pg_advisory_xact_lock(72310, 1)"))

    async def can_attach(self, child: int, parent: int) -> bool:
        if child == parent:
            return False
        cycle = await self.session.scalar(
            text("""
            WITH RECURSIVE ancestors(id) AS (
                SELECT CAST(:parent AS int)
                UNION
                SELECT r.referrer_id FROM referrals r JOIN ancestors a ON r.referred_id=a.id
                WHERE r.detached_at IS NULL
            )
            SELECT EXISTS(SELECT 1 FROM ancestors WHERE id=:child)
        """),
            {"parent": parent, "child": child},
        )
        return not cycle

    async def relevel(self, root: int, base: int) -> None:
        await self.session.execute(
            text("""
            WITH RECURSIVE children(id,depth) AS (
                SELECT CAST(:root AS int), CAST(:base AS int)
                UNION
                SELECT r.referred_id,least(3,c.depth+1)
                FROM referrals r JOIN children c ON r.referrer_id=c.id WHERE r.detached_at IS NULL
            )
            UPDATE referrals SET level=(CASE c.depth WHEN 1 THEN 'FIRST'
                    WHEN 2 THEN 'SECOND' ELSE 'THIRD' END)::referral_level
            FROM children c WHERE referred_id=c.id AND detached_at IS NULL AND depth>0
        """),
            {"root": root, "base": base},
        )

    async def balance(self, user_id: int) -> int:
        earned = (
            select(func.coalesce(func.sum(ReferralReward.amount), 0))
            .where(
                ReferralReward.user_id == user_id,
                ReferralReward.banked.is_(True),
                ReferralReward.is_issued.is_(True),
            )
            .scalar_subquery()
        )
        spent = (
            select(func.coalesce(func.sum(BonusWithdrawal.days), 0))
            .where(BonusWithdrawal.user_id == user_id)
            .scalar_subquery()
        )
        return int(await self.session.scalar(select(earned - spent)) or 0)

    async def create_referral(self, referral: ReferralDto) -> ReferralDto:
        db_referral = Referral(
            referrer_id=referral.referrer.id,
            referred_id=referral.referred.id,
            level=referral.level,
        )

        self.session.add(db_referral)
        await self.session.flush()
        await self.session.refresh(db_referral, attribute_names=["referrer", "referred"])

        logger.debug(
            f"Created referral: referrer id='{referral.referrer.id}' "
            f"invited referred id='{referral.referred.id}'"
        )
        return self._convert_to_referral_dto(db_referral)

    async def get_by_referred_id(self, referred_id: int) -> Optional[ReferralDto]:
        stmt = (
            select(Referral)
            .where(Referral.referred_id == referred_id, Referral.detached_at.is_(None))
            .options(selectinload(Referral.referrer), selectinload(Referral.referred))
        )
        db_referral = await self.session.scalar(stmt)

        if db_referral:
            logger.debug(f"Referrer for user_id '{referred_id}' found")
            return self._convert_to_referral_dto(db_referral)

        logger.debug(f"Referrer for user_id '{referred_id}' not found")
        return None

    async def get_referrals_count(self, referrer_id: int) -> int:
        stmt = (
            select(func.count())
            .select_from(Referral)
            .where(Referral.referrer_id == referrer_id, Referral.detached_at.is_(None))
        )
        count = await self.session.scalar(stmt) or 0

        logger.debug(f"User_id '{referrer_id}' has '{count}' referrals")
        return count

    async def get_referrals_list(
        self,
        referrer_id: int,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ReferralDto]:
        stmt = (
            select(Referral)
            .where(Referral.referrer_id == referrer_id, Referral.detached_at.is_(None))
            .options(selectinload(Referral.referred))
            .limit(limit)
            .offset(offset)
            .order_by(Referral.created_at.desc())
        )
        result = await self.session.scalars(stmt)
        db_referrals = cast(list, result.all())

        logger.debug(
            f"Retrieved '{len(db_referrals)}' referrals for user_id '{referrer_id}' "
            f"with limit '{limit}' and offset '{offset}'"
        )
        return self._convert_to_referral_list(db_referrals)

    async def create_reward(
        self,
        reward: ReferralRewardDto,
        referral_id: int,
    ) -> ReferralRewardDto | None:
        reward_data = self.retort.dump(reward)
        reward_data.pop("id", None)
        for field in ("created_at", "updated_at"):
            if reward_data.get(field) is None:
                reward_data.pop(field, None)
        if reward.payment_id is not None:
            stmt = (
                insert(ReferralReward)
                .values(**reward_data, referral_id=referral_id)
                .on_conflict_do_nothing()
                .returning(ReferralReward.id)
            )
            idx = await self.session.scalar(stmt)
            if idx is None:
                return None
            reward.id = idx
            return reward
        db_reward = ReferralReward(**reward_data, referral_id=referral_id)

        self.session.add(db_reward)
        await self.session.flush()

        logger.debug(f"Created reward amount '{reward.amount}' for referral ID '{referral_id}'")
        return self._convert_to_reward_dto(db_reward)

    async def mark_reward_as_issued(self, reward_id: int) -> None:
        stmt = update(ReferralReward).where(ReferralReward.id == reward_id).values(is_issued=True)
        await self.session.execute(stmt)
        logger.debug(f"Reward '{reward_id}' marked as issued")

    async def get_referral_chain(
        self,
        referred_id: int,
    ) -> tuple[Optional[ReferralDto], Optional[ReferralDto]]:
        first_level = await self.get_by_referred_id(referred_id)
        if not first_level:
            return None, None

        second_level = await self.get_by_referred_id(first_level.referrer.id)

        logger.debug(
            f"Referral chain for user_id '{referred_id}': "
            f"level 1 referrer id='{first_level.referrer.id}', "
            f"level 2 referrer id='{second_level.referrer.id if second_level else 'none'}'"
        )

        return first_level, second_level

    async def get_stats(self) -> ReferralStatisticsDto:
        # Legacy rows can all say FIRST. Infer depth from active edges without rewriting history.
        stmt = text("""
            SELECT count(*) AS total_referrals,
                   count(DISTINCT r.referrer_id) AS unique_referrers,
                   count(*) FILTER (WHERE p.id IS NULL) AS level_1_count,
                   count(*) FILTER (WHERE p.id IS NOT NULL AND g.id IS NULL) AS level_2_count,
                   count(g.id) AS level_3_count
              FROM referrals r
              LEFT JOIN referrals p ON p.referred_id = r.referrer_id AND p.detached_at IS NULL
              LEFT JOIN referrals g ON g.referred_id = p.referrer_id AND g.detached_at IS NULL
             WHERE r.detached_at IS NULL
        """)

        rewards_stmt = select(
            func.sum(case((ReferralReward.is_issued.is_(True), 1), else_=0)).label(
                "total_rewards_issued"
            ),
            func.sum(
                case(
                    (
                        and_(
                            ReferralReward.is_issued.is_(True),
                            ReferralReward.type == ReferralRewardType.POINTS,
                        ),
                        ReferralReward.amount,
                    ),
                    else_=0,
                )
            ).label("total_points_issued"),
            func.sum(
                case(
                    (
                        and_(
                            ReferralReward.is_issued.is_(True),
                            ReferralReward.type == ReferralRewardType.EXTRA_DAYS,
                        ),
                        ReferralReward.amount,
                    ),
                    else_=0,
                )
            ).label("total_days_issued"),
        )

        top_referrer_stmt = (
            select(
                Referral.referrer_id,
                func.count().label("referrals_count"),
            )
            .where(Referral.detached_at.is_(None))
            .group_by(Referral.referrer_id)
            .order_by(func.count().desc())
            .limit(1)
        )

        referral_row = (await self.session.execute(stmt)).mappings().one()
        reward_row = (await self.session.execute(rewards_stmt)).mappings().one()
        top_referrer_row = (await self.session.execute(top_referrer_stmt)).mappings().first()

        logger.debug("Referral stats fetched")
        return ReferralStatisticsDto(
            total_referrals=int(referral_row["total_referrals"] or 0),
            level_1_count=int(referral_row["level_1_count"] or 0),
            level_2_count=int(referral_row["level_2_count"] or 0),
            level_3_count=int(referral_row["level_3_count"] or 0),
            unique_referrers=int(referral_row["unique_referrers"] or 0),
            total_rewards_issued=int(reward_row["total_rewards_issued"] or 0),
            total_points_issued=int(reward_row["total_points_issued"] or 0),
            total_days_issued=int(reward_row["total_days_issued"] or 0),
            top_referrer_referrals_count=int(top_referrer_row["referrals_count"])
            if top_referrer_row
            else 0,
            top_referrer_id=top_referrer_row["referrer_id"] if top_referrer_row else None,
        )

    async def get_user_referral_stats(self, user_id: int) -> UserReferralStatsDto:
        # Referrer info: find the User who referred this user (referred_id = user_id)
        referrer_stmt = (
            select(User.telegram_id, User.email, User.username)
            .join(Referral, Referral.referrer_id == User.id)
            .where(Referral.referred_id == user_id, Referral.detached_at.is_(None))
        )

        invited_stmt = text("""
            WITH RECURSIVE tree(id, depth) AS (
                SELECT referred_id, 1 FROM referrals
                 WHERE referrer_id = :root AND detached_at IS NULL
                UNION ALL
                SELECT r.referred_id, t.depth+1
                  FROM referrals r JOIN tree t ON t.id = r.referrer_id
                 WHERE t.depth < 3 AND r.detached_at IS NULL
            )
            SELECT count(*) FILTER (WHERE depth=1) AS level_1,
                   count(*) FILTER (WHERE depth=2) AS level_2,
                   count(*) FILTER (WHERE depth=3) AS level_3
              FROM tree WHERE id <> :root
        """).bindparams(root=user_id)

        rewards_stmt = select(
            func.sum(
                case(
                    (
                        and_(
                            ReferralReward.is_issued.is_(True),
                            ReferralReward.type == ReferralRewardType.POINTS,
                        ),
                        ReferralReward.amount,
                    ),
                    else_=0,
                )
            ).label("reward_points"),
            func.sum(
                case(
                    (
                        and_(
                            ReferralReward.is_issued.is_(True),
                            ReferralReward.type == ReferralRewardType.EXTRA_DAYS,
                        ),
                        ReferralReward.amount,
                    ),
                    else_=0,
                )
            ).label("reward_days"),
        ).where(ReferralReward.user_id == user_id)

        referrer_row = (await self.session.execute(referrer_stmt)).mappings().first()
        invited_row = (await self.session.execute(invited_stmt)).mappings().one()
        rewards_row = (await self.session.execute(rewards_stmt)).mappings().one()

        return UserReferralStatsDto(
            referrer_telegram_id=referrer_row["telegram_id"] if referrer_row else None,
            referrer_email=referrer_row["email"] if referrer_row else None,
            referrer_username=referrer_row["username"] if referrer_row else None,
            referrals_level_1=int(invited_row["level_1"] or 0),
            referrals_level_2=int(invited_row["level_2"] or 0),
            referrals_level_3=int(invited_row["level_3"] or 0),
            reward_points=int(rewards_row["reward_points"] or 0),
            reward_days=int(rewards_row["reward_days"] or 0),
        )

    async def get_referrals_with_payment_count(self, user_id: int) -> int:
        paid = (
            select(Transaction.id)
            .where(Transaction.user_id == Referral.referred_id, PAID_PURCHASE)
            .exists()
        )
        stmt = select(func.count(Referral.id)).where(
            Referral.detached_at.is_(None), Referral.referrer_id == user_id, paid
        )
        count = await self.session.scalar(stmt) or 0

        logger.debug(f"User_id '{user_id}' has '{count}' referrals with payments")
        return int(count)

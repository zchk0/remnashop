from datetime import datetime
from typing import Final, Optional

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Currency
from app.modules.tobevpn.dto import YearlyPromocodeDto, YearlyStatsDto

# an order an admin issued by hand counts once it is paid
_RECEIVED: Final[str] = (
    "t.status = 'COMPLETED' AND (t.issued_by IS NULL OR t.paid_after_issue_at IS NOT NULL)"
)
_AMOUNT: Final[str] = "CAST(t.pricing ->> 'final_amount' AS numeric)"
_PAID_IN_PERIOD: Final[str] = f"""
    {_RECEIVED} AND NOT t.is_test AND {_AMOUNT} > 0
    AND t.created_at >= :start AND t.created_at < :end
"""
_PROMOCODE_COLUMNS: Final[str] = """
    p.id, p.code, p.is_active, p.deleted_at, p.reward_type::text AS reward_type, p.reward,
    p.reset_traffic, p.expires_at, p.yearly_reward_key
"""


class YearlyStatsRepository:
    """Reads the views of the tobevpn schema: they add what the old shop knew of its orders."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_stats(self, user_id: int, start: datetime, end: datetime) -> YearlyStatsDto:
        period = {"user_id": user_id, "start": start, "end": end}
        activity = await self._session.execute(
            text(f"""
                WITH ranking AS (
                    SELECT referrer_id, count(*) AS invited_count,
                           rank() OVER (ORDER BY count(*) DESC) AS referral_rank
                      FROM tobevpn.referrals
                     WHERE detached_at IS NULL AND created_at >= :start AND created_at < :end
                     GROUP BY referrer_id
                ), rewards AS (
                    SELECT sum(amount) FILTER (WHERE type = 'EXTRA_DAYS') AS days,
                           sum(amount) FILTER (WHERE type = 'POINTS') AS points
                      FROM tobevpn.referral_rewards
                     WHERE user_id = :user_id AND is_issued
                       AND updated_at >= :start AND updated_at < :end
                )
                SELECT coalesce(ranking.invited_count, 0) AS invited_count,
                       ranking.referral_rank,
                       (SELECT count(*) FROM tobevpn.referrals AS r
                         WHERE r.referrer_id = :user_id AND r.detached_at IS NULL
                           AND r.created_at < :end
                           AND EXISTS (SELECT FROM tobevpn.transactions AS t
                                        WHERE t.user_id = r.referred_id AND {_PAID_IN_PERIOD})
                       ) AS invited_with_purchase_count,
                       coalesce(rewards.days, 0) AS referral_bonus_days,
                       coalesce(rewards.points, 0) AS referral_bonus_points,
                       (SELECT count(*) FROM tobevpn.promocode_activations
                         WHERE user_id = :user_id AND status = 'APPLIED'
                           AND activated_at >= :start AND activated_at < :end
                       ) AS applied_promocode_count,
                       (SELECT count(*) FROM tobevpn.channel_claims
                         WHERE user_id = :user_id AND status = 'completed'
                           AND completed_at >= :start AND completed_at < :end
                       ) AS completed_task_count
                  FROM rewards LEFT JOIN ranking ON ranking.referrer_id = :user_id
            """),
            period,
        )
        payments = await self._session.execute(
            text(f"""
                SELECT t.currency::text AS currency, sum({_AMOUNT}) AS spent,
                       count(*) FILTER (WHERE t.purchase_type <> 'RENEW') AS purchases,
                       count(*) FILTER (WHERE t.purchase_type = 'RENEW') AS renewals
                  FROM tobevpn.transactions AS t
                 WHERE t.user_id = :user_id AND {_PAID_IN_PERIOD}
                 GROUP BY t.currency
                 ORDER BY t.currency
            """),
            period,
        )
        paid = payments.mappings().all()
        return YearlyStatsDto(
            **activity.mappings().one(),
            purchase_count=sum(row["purchases"] for row in paid),
            renewal_count=sum(row["renewals"] for row in paid),
            spent_by_currency={Currency(row["currency"]): row["spent"] for row in paid},
        )

    async def is_paid_subscription(self, user_id: int, subscription_id: int) -> bool:
        """Whether the plan's latest order brought money and nothing free replaced it since."""
        # an order names the plan it was for, not the subscription it went to
        return bool(
            await self._session.scalar(
                text(f"""
                    SELECT (
                        SELECT latest.is_paid
                          FROM (
                              SELECT coalesce(t.fulfilled_at, t.created_at) AS completed_at,
                                     t.fulfilled_at, ({_RECEIVED} AND {_AMOUNT} > 0) AS is_paid
                                FROM tobevpn.transactions AS t
                               WHERE t.user_id = s.user_id AND NOT t.is_test
                                 AND CAST(t.plan_snapshot ->> 'id' AS integer)
                                     = CAST(s.plan_snapshot ->> 'id' AS integer)
                                 AND t.plan_snapshot ->> 'panel_key'
                                     IS NOT DISTINCT FROM s.plan_snapshot ->> 'panel_key'
                                 AND t.status IN ('COMPLETED', 'REFUNDED')
                               ORDER BY coalesce(t.fulfilled_at, t.created_at) DESC, t.id DESC
                               LIMIT 1
                          ) AS latest
                         WHERE (latest.fulfilled_at IS NULL OR latest.fulfilled_at >= s.created_at)
                           AND NOT EXISTS (
                               SELECT FROM tobevpn.promocode_activations AS a
                                WHERE a.user_id = s.user_id AND a.status = 'APPLIED'
                                  AND a.reward_type_snapshot = 'SUBSCRIPTION'
                                  AND (a.target_subscription_id = s.id
                                       OR a.target_subscription_id IS NULL)
                                  AND a.activated_at >= latest.completed_at
                           )
                    )
                      FROM tobevpn.subscriptions AS s
                     WHERE s.id = :subscription_id AND s.user_id = :user_id
                """),
                {"user_id": user_id, "subscription_id": subscription_id},
            )
        )

    async def find_promocode(self, key: str) -> Optional[YearlyPromocodeDto]:
        result = await self._session.execute(
            text(f"""
                SELECT {_PROMOCODE_COLUMNS} FROM tobevpn.promocodes AS p
                 WHERE p.yearly_reward_key = :key
            """),
            {"key": key},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def find_granted(self, user_id: int, year: int) -> Optional[YearlyPromocodeDto]:
        result = await self._session.execute(
            text(f"""
                SELECT {_PROMOCODE_COLUMNS} FROM tobevpn.promocodes AS p
                  JOIN tobevpn.yearly_reward_grants AS g ON g.promocode_id = p.id
                 WHERE g.user_id = :user_id AND g.campaign_year = :year
            """),
            {"user_id": user_id, "year": year},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def grant(self, user_id: int, year: int, promocode_id: int) -> None:
        """Keeps an earlier grant, writes none for a code switched off meanwhile."""
        # an activation locks the code before the user, so the code goes first here too
        await self._session.execute(
            text("""
                INSERT INTO tobevpn.yearly_reward_grants (user_id, campaign_year, promocode_id)
                SELECT CAST(:user_id AS integer), CAST(:year AS integer), p.id
                  FROM tobevpn.promocodes AS p
                 WHERE p.id = :promocode_id AND p.is_active AND p.deleted_at IS NULL
                   FOR KEY SHARE
                ON CONFLICT (user_id, campaign_year) DO NOTHING
            """),
            {"user_id": user_id, "year": year, "promocode_id": promocode_id},
        )

    async def is_applied(self, user_id: int, promocode_id: int) -> bool:
        return bool(
            await self._session.scalar(
                text("""
                    SELECT EXISTS (
                        SELECT FROM tobevpn.promocode_activations
                         WHERE user_id = :user_id AND promocode_id = :promocode_id
                           AND status = 'APPLIED'
                    )
                """),
                {"user_id": user_id, "promocode_id": promocode_id},
            )
        )

    def _to_dto(self, row: RowMapping) -> YearlyPromocodeDto:
        return YearlyPromocodeDto.model_validate(dict(row))

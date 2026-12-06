from datetime import datetime, timezone

from src.application.common.dao import PromocodeDao, SubscriptionDao, TransactionDao
from src.application.common.uow import UnitOfWork
from src.application.dto import PromocodeDto, UserDto
from src.application.dto.statistics import UserYearlyStatsDto, YearlyRewardDto
from src.core.enums import (
    Currency,
    PromocodeActivationStatus,
    PromocodeRewardType,
    SubscriptionStatus,
)

_CAMPAIGN_YEAR = 2026
# Cover local January 1–14 in time zones from UTC+14 to UTC−12.
_ISSUE_START = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
_ISSUE_END = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
_REDEEM_END = datetime(2027, 1, 31, 17, tzinfo=timezone.utc)
_LOYALTY_CUTOFF = datetime(2026, 9, 1, tzinfo=timezone.utc)

_TITLES = {
    "NY26-BIG-THANKS": "👑 Легенда свободного интернета",
    "NY26-THANKS": "🐺 Волк с VPN-стрит",
    "NY26-FRIENDS": "🤝 Реферальный магнат",
    "NY26-RENEW": "🔄 Архитектор свободы",
    "NY26-LOYAL": "🗓️ Тот кто стоял у истоков",
    "NY26-GIFT": "🎁 Новогодний подарок",
}


def _reward_key(user: UserDto, stats: UserYearlyStatsDto) -> str:
    spent_rub = stats.spent_by_currency.get(Currency.RUB, 0)
    if spent_rub >= 1500:
        return "NY26-BIG-THANKS"
    if spent_rub >= 900:
        return "NY26-THANKS"
    if stats.invited_with_purchase_count >= 2:
        return "NY26-FRIENDS"
    if stats.renewal_count >= 2:
        return "NY26-RENEW"
    if user.created_at is not None and user.created_at <= _LOYALTY_CUTOFF:
        return "NY26-LOYAL"
    return "NY26-GIFT"


def _duration_description(days: int) -> str:
    word = "дней"
    if days % 100 not in range(11, 15):
        if days % 10 == 1:
            word = "день"
        elif days % 10 in (2, 3, 4):
            word = "дня"
    return f"+{days} {word} к подписке и сброс использованного трафика"


def _is_available(promo: PromocodeDto | None, now: datetime) -> bool:
    return (
        promo is not None
        and promo.is_active
        and promo.deleted_at is None
        and promo.reward_type == PromocodeRewardType.DURATION
        and promo.reset_traffic
        and promo.reward is not None
        and promo.reward > 0
        and promo.expires_at is not None
        and now < promo.expires_at
        and promo.yearly_reward_key in _TITLES
    )


class YearlyRewardService:
    def __init__(
        self,
        promocode_dao: PromocodeDao,
        transaction_dao: TransactionDao,
        subscription_dao: SubscriptionDao,
        uow: UnitOfWork,
    ) -> None:
        self.promocode_dao = promocode_dao
        self.transaction_dao = transaction_dao
        self.subscription_dao = subscription_dao
        self.uow = uow

    async def get_reward(
        self, user: UserDto, year: int | None, stats: UserYearlyStatsDto, now: datetime
    ) -> YearlyRewardDto | None:
        if year != _CAMPAIGN_YEAR or user.is_blocked or not _ISSUE_START <= now < _REDEEM_END:
            return None

        promo = await self.promocode_dao.get_yearly_reward_grant(user.id, year)
        if promo is None and now < _ISSUE_END and await self._has_paid_subscription(user.id, now):
            candidate = await self.promocode_dao.get_yearly_reward_promocode(
                _reward_key(user, stats)
            )
            if candidate is not None and _is_available(candidate, now):
                async with self.uow:
                    await self.promocode_dao.issue_yearly_reward(user.id, year, candidate.id)
                    await self.uow.commit()
                # Another request may have assigned a different tier first.
                promo = await self.promocode_dao.get_yearly_reward_grant(user.id, year)

        if promo is None or not _is_available(promo, now):
            return None
        assert promo.yearly_reward_key is not None
        assert promo.reward is not None
        assert promo.expires_at is not None
        activation = await self.promocode_dao.get_activation_by_user(promo.id, user.id)
        return YearlyRewardDto(
            code=promo.code,
            title=_TITLES[promo.yearly_reward_key],
            description=_duration_description(promo.reward),
            expires_at=min(promo.expires_at, _REDEEM_END),
            claimed=(
                activation is not None and activation.status == PromocodeActivationStatus.APPLIED
            ),
        )

    async def _has_paid_subscription(self, user_id: int, now: datetime) -> bool:
        sub = await self.subscription_dao.get_current(user_id)
        if (
            sub is None
            or sub.created_at is None
            or sub.is_trial
            or sub.is_unlimited
            or sub.expire_at <= now
            or sub.status not in {SubscriptionStatus.ACTIVE, SubscriptionStatus.LIMITED}
        ):
            return False
        return await self.transaction_dao.has_paid_subscription(
            user_id, sub.id, sub.plan_snapshot.id, sub.created_at
        )

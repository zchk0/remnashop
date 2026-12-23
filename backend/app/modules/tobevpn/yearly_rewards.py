"""The 2026 New Year reward: who gets which promocode and how the apps show it."""

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Final, Optional

from app.core.enums import Currency, PromocodeRewardType, SubscriptionStatus
from app.modules.subscriptions import SubscriptionDto
from app.modules.tobevpn.dto import YearlyPromocodeDto, YearlyRewardDto, YearlyStatsDto


class YearlyRewardKey(StrEnum):
    BIG_THANKS = "NY26-BIG-THANKS"
    THANKS = "NY26-THANKS"
    FRIENDS = "NY26-FRIENDS"
    RENEW = "NY26-RENEW"
    LOYAL = "NY26-LOYAL"
    GIFT = "NY26-GIFT"


CAMPAIGN_YEAR: Final[int] = 2026
# local January 1-14 in every time zone from UTC+14 to UTC-12
_ISSUE_START: Final[datetime] = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
_ISSUE_END: Final[datetime] = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
_REDEEM_END: Final[datetime] = datetime(2027, 1, 31, 17, tzinfo=timezone.utc)
_LOYALTY_CUTOFF: Final[datetime] = datetime(2026, 9, 1, tzinfo=timezone.utc)
_BIG_THANKS_RUB: Final[int] = 1500
_THANKS_RUB: Final[int] = 900
_MIN_PAYING_INVITEES: Final[int] = 2
_MIN_RENEWALS: Final[int] = 2

_TITLES: Final[dict[str, str]] = {
    YearlyRewardKey.BIG_THANKS: "👑 Легенда свободного интернета",
    YearlyRewardKey.THANKS: "🐺 Волк с VPN-стрит",
    YearlyRewardKey.FRIENDS: "🤝 Реферальный магнат",
    YearlyRewardKey.RENEW: "🔄 Архитектор свободы",
    YearlyRewardKey.LOYAL: "🗓️ Тот кто стоял у истоков",
    YearlyRewardKey.GIFT: "🎁 Новогодний подарок",
}


def is_campaign_open(year: Optional[int], now: datetime) -> bool:
    """`year` as the app asked for it: a request without one gets no reward."""
    return year == CAMPAIGN_YEAR and _ISSUE_START <= now < _REDEEM_END


def is_issuing(now: datetime) -> bool:
    return _ISSUE_START <= now < _ISSUE_END


def reward_key(registered_at: Optional[datetime], stats: YearlyStatsDto) -> YearlyRewardKey:
    spent_rub = stats.spent_by_currency.get(Currency.RUB, Decimal(0))
    if spent_rub >= _BIG_THANKS_RUB:
        return YearlyRewardKey.BIG_THANKS
    if spent_rub >= _THANKS_RUB:
        return YearlyRewardKey.THANKS
    if stats.invited_with_purchase_count >= _MIN_PAYING_INVITEES:
        return YearlyRewardKey.FRIENDS
    if stats.renewal_count >= _MIN_RENEWALS:
        return YearlyRewardKey.RENEW
    if registered_at is not None and registered_at <= _LOYALTY_CUTOFF:
        return YearlyRewardKey.LOYAL
    return YearlyRewardKey.GIFT


def is_rewardable(subscription: SubscriptionDto, now: datetime) -> bool:
    """A running term the reward's days can be added to. Whether it was paid is the
    orders' to tell."""
    return (
        not subscription.is_trial
        and not subscription.is_unlimited
        and subscription.expire_at > now
        and subscription.status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.LIMITED)
    )


def shown_reward(
    promocode: YearlyPromocodeDto, *, is_claimed: bool, now: datetime
) -> Optional[YearlyRewardDto]:
    """None when the code can't be redeemed as the reward it was set up to be."""
    title = _TITLES.get(promocode.yearly_reward_key or "")
    if (
        title is None
        or not promocode.is_active
        or promocode.deleted_at is not None
        or promocode.reward_type != PromocodeRewardType.DURATION
        or not promocode.reset_traffic
        or promocode.reward is None
        or promocode.reward <= 0
        or promocode.expires_at is None
        or now >= promocode.expires_at
    ):
        return None
    return YearlyRewardDto(
        code=promocode.code,
        title=title,
        description=_description(promocode.reward),
        expires_at=min(promocode.expires_at, _REDEEM_END),
        claimed=is_claimed,
    )


def _description(days: int) -> str:
    word = "дней"
    if days % 100 not in range(11, 15):
        if days % 10 == 1:
            word = "день"
        elif days % 10 in (2, 3, 4):
            word = "дня"
    return f"+{days} {word} к подписке и сброс использованного трафика"

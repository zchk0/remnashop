from calendar import monthrange
from datetime import datetime, timedelta

from src.application.common import Remnawave
from src.application.dto import SubscriptionDto
from src.core.constants import UNLIMITED_EXPIRE_YEAR
from src.core.enums import SubscriptionStatus
from src.core.types import RemnaUserDto
from src.core.utils.panel_identity import subscription_ref


def term_end(start: datetime, days: int, anchor: int | None = None) -> tuple[datetime, int | None]:
    """Plan terms only. Manual grants and bonuses still add exact days."""
    if days < 0:
        raise ValueError("Negative subscription duration")
    if not days:
        last = monthrange(UNLIMITED_EXPIRE_YEAR, start.month)[1]
        return start.replace(year=UNLIMITED_EXPIRE_YEAR, day=min(start.day, last)), None
    if days % 365 == 0:
        months = 12 * (days // 365)
    elif days % 30 == 0:
        months = days // 30
    else:
        return start + timedelta(days=days), None
    if not anchor or start.day != min(anchor, monthrange(start.year, start.month)[1]):
        anchor = start.day
    years, month = divmod(start.month - 1 + months, 12)
    year = start.year + years
    return start.replace(
        year=year, month=month + 1, day=min(anchor, monthrange(year, month + 1)[1])
    ), anchor


def renewal_term(
    current: SubscriptionDto | None, now: datetime, days: int, *, paid: bool
) -> tuple[datetime, datetime, int | None]:
    if current and (
        current.expire_at > now or (paid and current.grace_until and current.grace_until > now)
    ):
        end, anchor = term_end(current.expire_at, days, current.term_anchor_day)
        if end > now:
            return current.expire_at, end, anchor
    end, anchor = term_end(now, days)
    return now, end, anchor


def leave_grace(sub: SubscriptionDto) -> None:
    if sub.grace_until:
        sub.grace_ended_at = sub.grace_until
        sub.grace_until = None
    if sub.status == SubscriptionStatus.EXPIRED or sub.expiry_disabled_at:
        sub.status = SubscriptionStatus.ACTIVE
    sub.expiry_disabled_at = None
    sub.expiry_disable_warned_at = None
    sub.expiry_disable_handled_at = None


async def apply_exact_extension(
    panel: Remnawave, sub: SubscriptionDto, end: datetime
) -> RemnaUserDto:
    """Bonus and manual days keep their exact length and leave temporary access."""
    restore = bool(sub.grace_until or sub.expiry_disabled_at)
    sub.term_anchor_day = None
    sub.expire_at = end
    if restore:
        leave_grace(sub)
        return await panel.update_user_subscription(subscription_ref(sub), subscription=sub)
    return await panel.update_user_expire_at(subscription_ref(sub), end)

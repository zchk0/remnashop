from collections.abc import Sequence
from decimal import Decimal

from app.core.constants import ZERO_AMOUNT
from app.core.enums import Currency, PlanAvailability
from app.modules.plans import PlanDto, is_plan_purchasable_by
from app.modules.subscriptions import PlanSnapshot, ReferrerLookup, SubscriptionRepository
from app.modules.tobevpn.dto import DevicePriceDto
from app.modules.users import UserDto


class DeviceCatalogue:
    """The plans the apps list: also those checkout refuses for now, shown without a price."""

    def __init__(
        self, subscriptions: SubscriptionRepository, referrer_lookup: ReferrerLookup
    ) -> None:
        self._subscriptions = subscriptions
        self._referrer_lookup = referrer_lookup

    async def available(self, plans: Sequence[PlanDto], user: UserDto) -> list[PlanDto]:
        """Inside the caller's unit of work."""
        listed = [
            plan
            for plan in plans
            if plan.is_active
            and not plan.is_trial
            and plan.availability is not PlanAvailability.LINK
        ]
        if not listed:
            return []
        has_purchase_history = await self._subscriptions.has_any_subscription(
            user.id, include_trial=False
        )
        has_referrer = await self._referrer_lookup.has_referrer(user.id)
        return [
            plan
            for plan in listed
            if is_plan_purchasable_by(
                plan, user, has_purchase_history=has_purchase_history, has_referrer=has_referrer
            )
        ]


def discount_percent(user: UserDto) -> int:
    """The discount the apps show: the larger of the customer's two."""
    return min(100, max(user.personal_discount, user.purchase_discount, 0))


def is_renewal(snapshot: PlanSnapshot, plan: PlanDto) -> bool:
    """A plan edited since the purchase is sold to its own subscriber as a change."""
    return (
        snapshot.plan_id == plan.id
        and snapshot.traffic_limit == plan.traffic_limit
        and snapshot.device_limit == plan.device_limit
        and snapshot.traffic_limit_strategy == plan.traffic_limit_strategy
        and sorted(snapshot.internal_squads) == sorted(plan.internal_squads)
        and snapshot.external_squad == plan.external_squad
    )


def list_prices(
    plan: PlanDto, anchor: Currency, *, show_discount: bool
) -> dict[int, list[DevicePriceDto]]:
    """Pinned prices by duration id, with what a longer period saves over the shortest one."""
    amounts = {
        duration.id: [
            (anchor, duration.base_price),
            *((item.currency, item.price) for item in duration.overrides),
        ]
        for duration in plan.durations
    }
    limited = [duration for duration in plan.durations if duration.days > 0]
    shortest = min(limited, key=lambda duration: duration.days, default=None)

    def saved(currency: Currency, price: Decimal, days: int) -> int:
        if not show_discount or shortest is None or days <= 0 or price <= 0:
            return 0
        base = _price_in(amounts[shortest.id], currency)
        if not base or base <= 0:
            return 0
        baseline = base * days
        return max(0, int((baseline - price * shortest.days) * 100 / baseline))

    return {
        duration.id: [
            DevicePriceDto(
                currency=currency,
                amount=price,
                discount_percent=saved(currency, price, duration.days),
            )
            for currency, price in amounts[duration.id]
        ]
        for duration in plan.durations
    }


def _price_in(amounts: list[tuple[Currency, Decimal]], currency: Currency) -> Decimal:
    return next((price for listed, price in amounts if listed is currency), ZERO_AMOUNT)

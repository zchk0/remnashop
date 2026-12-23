import asyncio
import re
from typing import Final, Optional

import httpx
from loguru import logger
from remnapy.exceptions import ApiError

from app.core.constants import BUY_START_PAYLOAD, PLAN_START_PREFIX, T_ME
from app.core.db.uow import UnitOfWork
from app.core.enums import PurchaseType
from app.modules.plans import PlanDto, PlanRepository
from app.modules.pricing import PricingRepository
from app.modules.subscriptions import SubscriptionDto, SubscriptionRepository
from app.modules.tobevpn.catalogue import DeviceCatalogue, is_renewal, list_prices
from app.modules.tobevpn.dto import DeviceCatalogueDto, DeviceDurationDto, DevicePlanDto
from app.modules.tobevpn.repository import DevicePlanRepository, DeviceSubscriptionRepository
from app.modules.transactions import CataloguePlanDto, PlanQuotesDto, QuoteCatalogueUseCase
from app.modules.users import UserDto, UserRepository

# a change credit asks the panel once per price: past this the apps get the plans without prices
_PRICING_TIMEOUT_S: Final[float] = 8.0
# what fits Telegram's 64 characters of a start payload after the prefix
_LINKED_CODE: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z0-9_-]{1,59}")


def _purchase_type(plan: PlanDto, current: Optional[SubscriptionDto]) -> PurchaseType:
    if current is None:
        return PurchaseType.NEW
    if not current.is_unlimited and is_renewal(current.plan_snapshot, plan):
        return PurchaseType.RENEW
    return PurchaseType.CHANGE


def _start_param(plan: PlanDto, purchase: PurchaseType) -> str:
    # a renewal and a change start from the bot's list, where the subscription is picked
    if purchase is PurchaseType.NEW and _LINKED_CODE.fullmatch(plan.public_code):
        return f"{PLAN_START_PREFIX}{plan.public_code}"
    return BUY_START_PAYLOAD


class GetDeviceCatalogueUseCase:
    """Prices are the customer's own, so nothing here is kept between requests."""

    def __init__(
        self,
        users: UserRepository,
        plans: PlanRepository,
        pricing: PricingRepository,
        subscriptions: SubscriptionRepository,
        device_subscriptions: DeviceSubscriptionRepository,
        device_plans: DevicePlanRepository,
        catalogue: DeviceCatalogue,
        quote_catalogue_use_case: QuoteCatalogueUseCase,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._plans = plans
        self._pricing = pricing
        self._subscriptions = subscriptions
        self._device_subscriptions = device_subscriptions
        self._device_plans = device_plans
        self._catalogue = catalogue
        self._quote_catalogue_use_case = quote_catalogue_use_case
        self._uow = uow

    async def execute(self, telegram_id: int) -> Optional[DeviceCatalogueDto]:
        async with self._uow:
            user = await self._users.find_by_telegram_id(telegram_id)
            if user is None or user.deleted_at is not None:
                return None
            plans = await self._catalogue.available(await self._plans.list_active(), user)
            ref = await self._device_subscriptions.find_current(user.id)
            current = await self._subscriptions.get_by_id(ref.id) if ref is not None else None
            anchor = (await self._pricing.get_settings()).anchor_currency
            discounted = await self._device_plans.list_showing_discount()
        purchases = {plan.id: _purchase_type(plan, current) for plan in plans}
        username, quotes = await self._quote(user, plans, purchases, current)
        listed: list[DevicePlanDto] = []
        for plan in plans:
            quoted = quotes.get(plan.id)
            sold = username if quoted is not None and quoted.is_sold else None
            param = _start_param(plan, purchases[plan.id])
            prices = list_prices(plan, anchor, show_discount=plan.id in discounted)
            listed.append(
                DevicePlanDto(
                    plan=plan,
                    purchase_type=purchases[plan.id],
                    start_param=param,
                    payment_url=f"{T_ME}{sold}?start={param}" if sold else "",
                    durations=[
                        DeviceDurationDto(
                            id=duration.id,
                            days=duration.days,
                            order_index=duration.order_index,
                            prices=prices[duration.id],
                            methods=quoted.durations.get(duration.days, []) if quoted else [],
                        )
                        for duration in plan.durations
                    ],
                )
            )
        return DeviceCatalogueDto(
            discount_percent=min(100, max(user.personal_discount, user.purchase_discount, 0)),
            plans=listed,
        )

    async def _quote(
        self,
        user: UserDto,
        plans: list[PlanDto],
        purchases: dict[int, PurchaseType],
        current: Optional[SubscriptionDto],
    ) -> tuple[Optional[str], dict[int, PlanQuotesDto]]:
        items = [
            CataloguePlanDto(
                plan_id=plan.id,
                days=[duration.days for duration in plan.durations],
                purchase=purchases[plan.id],
                target_id=current.id if current is not None else None,
                code=plan.public_code,
            )
            for plan in plans
            if plan.durations
        ]
        # a blocked customer still sees the plans, with nothing to pay with
        if not items or user.is_blocked:
            return None, {}
        try:
            async with asyncio.timeout(_PRICING_TIMEOUT_S):
                result = await self._quote_catalogue_use_case(user, items)
        except (TimeoutError, ApiError, httpx.HTTPError) as error:
            logger.warning(f"{user.log} Device catalogue left without prices: {error!r}")
            return None, {}
        return result.bot_username, result.plans

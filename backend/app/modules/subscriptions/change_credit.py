from datetime import datetime
from decimal import Decimal
from typing import Optional

from remnapy import RemnawaveSDK

from app.core.constants import ZERO_AMOUNT
from app.core.db.uow import UnitOfWork
from app.core.enums import Currency
from app.core.utils.money import round_cents
from app.core.utils.time import datetime_now
from app.modules.pricing import CurrencyRateTable, PricingRepository
from app.modules.settings import SettingsRepository, ShopSettingsDto
from app.modules.subscriptions.credit import (
    remaining_term_credit,
    traffic_left_share,
    traffic_pace,
    unlimited_credit,
)
from app.modules.subscriptions.dto import CreditSegmentDto, SubscriptionDto
from app.modules.subscriptions.lifecycle import SubscriptionLifecycleService
from app.modules.subscriptions.unlimited import is_unlimited_expiry


class ChangeCredit:
    """The credit of one subscription, read once for any number of prices."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        old: SubscriptionDto,
        shop: ShopSettingsDto,
        segments: list[CreditSegmentDto],
        rates: CurrencyRateTable,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._old = old
        self._shop = shop
        self._segments = segments
        self._rates = rates
        self._traffic_left_known = False
        self._traffic_left_share: Optional[Decimal] = None

    async def days(
        self, *, currency: Currency, list_price: Decimal, duration_days: int, now: datetime
    ) -> tuple[Decimal, int]:
        """The credit in `currency` and the days it buys. Divided by the list price:
        at the discounted rate a 90%-off checkout would buy 10x the credit days."""
        old = self._old
        if not self._shop.plan_change_credit_enabled or duration_days <= 0:
            return ZERO_AMOUNT, 0
        daily_rate_new = list_price / Decimal(duration_days)
        # an unlimited term has no remaining days to credit
        if daily_rate_new <= 0 or old.is_trial or is_unlimited_expiry(old.expire_at):
            return ZERO_AMOUNT, 0
        credit = remaining_term_credit(
            self._segments,
            now=now,
            expire_at=old.expire_at,
            convert=lambda amount, source: self._rates.convert(amount, source, currency),
        )
        if credit > 0 and self._shop.plan_change_traffic_cap_enabled:
            traffic_left = await self._traffic_left()
            if traffic_left is not None:
                credit *= traffic_pace(
                    self._segments, now=now, expire_at=old.expire_at, traffic_left=traffic_left
                )
        return credit, int(credit / daily_rate_new)

    def unlimited(self, currency: Currency) -> Decimal:
        """What a change from an unlimited subscription to another unlimited plan takes
        off the price: what was paid for it and not replaced or used up since."""
        if not self._old.is_unlimited or self._old.is_trial:
            return ZERO_AMOUNT
        credit = unlimited_credit(
            self._segments,
            now=datetime_now(),
            convert=lambda amount, source: self._rates.convert(amount, source, currency),
        )
        # taken off a price and stored on the order
        return round_cents(credit)

    async def _traffic_left(self) -> Optional[Decimal]:
        if not self._traffic_left_known:
            if traffic_left_share(self._old, 0) is not None:
                panel_user = await self._remnawave_sdk.users.get_user_by_id(
                    self._old.remnawave_user_id
                )
                self._traffic_left_share = traffic_left_share(
                    self._old, int(panel_user.used_traffic_bytes)
                )
            self._traffic_left_known = True
        return self._traffic_left_share


class ChangeCreditCalculator:
    """What a change to a fixed-term plan credits as days: the purchase that applies it
    and the quote that shows it must agree."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        uow: UnitOfWork,
        pricing_repository: PricingRepository,
        settings_repository: SettingsRepository,
        lifecycle_service: SubscriptionLifecycleService,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._uow = uow
        self._pricing_repository = pricing_repository
        self._settings_repository = settings_repository
        self._lifecycle_service = lifecycle_service

    async def load(self, old: SubscriptionDto) -> ChangeCredit:
        async with self._uow:
            shop = await self._settings_repository.get_shop_settings()
            segments = await self._lifecycle_service.credit_segments(old.id)
            rates = await self._pricing_repository.get_rate_table()
        return ChangeCredit(self._remnawave_sdk, old, shop, segments, rates)

    async def credit(
        self,
        old: SubscriptionDto,
        *,
        currency: Currency,
        list_price: Decimal,
        duration_days: int,
        now: datetime,
    ) -> tuple[Decimal, int]:
        loaded = await self.load(old)
        return await loaded.days(
            currency=currency, list_price=list_price, duration_days=duration_days, now=now
        )

    async def unlimited_credit(self, old: SubscriptionDto, currency: Currency) -> Decimal:
        return (await self.load(old)).unlimited(currency)

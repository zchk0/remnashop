from dataclasses import replace
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from loguru import logger

from src.application.dto import PlanDto, PlanDurationDto, PlanSnapshotDto, PriceDetailsDto, UserDto
from src.application.services.price_book import PricingSource, QuoteContext, rate_for, rounded
from src.core.enums import Currency, PurchaseType
from src.core.exceptions import CheckoutPriceChangedError, PriceNotFoundError


class PricingService:
    def __init__(
        self, source: PricingSource | None = None, context: QuoteContext | None = None
    ) -> None:
        self.source = source
        self.context = context

    async def prepare(self, user: UserDto, plan: PlanDto, kind: PurchaseType) -> "PricingService":
        if self.source is None:
            return self
        return PricingService(self.source, await self.source.load(user, plan, kind))

    async def validate(
        self,
        user: UserDto,
        snapshot: PlanSnapshotDto,
        kind: PurchaseType,
        currency: Currency,
        shown: PriceDetailsDto,
    ) -> "PricingService":
        # The checkout unit of work retains this owner's lock through the pending insert.
        if self.source is None:
            return self
        user, plan = await self.source.lock(user.id, snapshot.id)
        duration = plan.get_duration(snapshot.duration)
        if duration is None or plan.is_trial != snapshot.is_trial:
            raise CheckoutPriceChangedError("Plan changed")
        try:
            scoped = await self.prepare(user, plan, kind)
            price = scoped.calculate_for_duration(user, duration, currency, not plan.is_trial)
        except PriceNotFoundError as e:
            raise CheckoutPriceChangedError("Currency changed") from e
        if price != shown:
            raise CheckoutPriceChangedError("Price or discount changed")
        return scoped

    def projected(self, plan: PlanDto) -> PlanDto:
        return self.context.plan if self.context else plan

    @property
    def dynamic(self) -> bool:
        if not self.context:
            return False
        book = self.context.book
        return bool(
            book.sales or book.credit or book.tiers or book.bases or book.markups or book.rates
        )

    @property
    def transient(self) -> bool:
        # Never turn a temporary sale, loyalty benefit or change credit into a recurring charge.
        ctx = self.context
        return bool(ctx and (ctx.sale or ctx.loyalty or ctx.amounts))

    def get_duration_discount(
        self,
        plan: PlanDto,
        duration: PlanDurationDto,
        currency: Currency,
        *,
        applied_discount_percent: int = 0,
    ) -> int:
        """Combine duration and user savings before rounding the payable amount."""
        plan = self.projected(plan)
        duration = plan.get_duration(duration.days) or duration
        if not plan.show_duration_discount or duration.days <= 0 or duration.free:
            return 0

        shortest = min(
            (item for item in plan.durations if item.days > 0),
            key=lambda item: item.days,
            default=None,
        )
        if shortest is None or duration.days < shortest.days:
            return 0

        base_price = next((p.price for p in shortest.prices if p.currency == currency), None)
        if base_price is None or base_price <= 0:
            return 0

        price = (
            duration.get_price(currency)
            * (Decimal(100) - Decimal(applied_discount_percent))
            / Decimal(100)
        )
        if price <= 0:
            return 0

        baseline = base_price * Decimal(duration.days)
        savings = baseline - price * Decimal(shortest.days)
        discount = savings * Decimal(100) / baseline
        return max(0, int(discount))

    def _discount(self, user: UserDto) -> tuple[int, str]:
        best = max(
            (
                (user.personal_discount or 0, "personal"),
                (user.purchase_discount or 0, "purchase"),
                (self.context.loyalty if self.context else 0, "loyalty"),
            ),
            key=lambda pair: pair[0],
        )
        return (min(100, best[0]), best[1]) if best[0] > 0 else (0, "none")

    def is_largest_discount_personal(self, user: UserDto) -> bool:
        return self._discount(user)[1] == "personal"

    def get_effective_discount(self, user: UserDto) -> int:
        return self._discount(user)[0]

    def calculate(
        self,
        user: UserDto,
        price: Decimal,
        currency: Currency,
        apply_discount: bool = True,
        *,
        days: int | None = None,
    ) -> PriceDetailsDto:
        ctx = self.context
        markup = ctx.markup if ctx and price else 0
        if markup:
            price = self.apply_currency_rules(price * (100 + markup) / 100, currency)
        credit, extra = (
            ctx.credit(price, currency, days) if ctx and days is not None else (Decimal(0), 0)
        )
        sale = ctx.sale if ctx and price else 0
        payable = price - credit
        if credit and payable > 0:
            payable = self.apply_currency_rules(payable, currency)
        percent, source = (
            self._discount(user) if payable > 0 and apply_discount and sale < 100 else (0, "none")
        )
        total = payable * (100 - sale) * (100 - percent) / 10000
        final = (
            self.apply_currency_rules(total, currency)
            if total > 0 and (sale or percent)
            else max(total, Decimal(0))
        )
        if final == payable and not sale:
            percent, source = 0, "none"
        return PriceDetailsDto(
            original_amount=price,
            discount_percent=percent,
            discount_source=source,
            final_amount=final,
            plan_discount_percent=sale,
            customer_markup=markup,
            change_credit=credit,
            credit_days=extra,
            credit_from=ctx.old.id if ctx and ctx.old and (credit or extra) else None,
        )

    def calculate_for_duration(
        self,
        user: UserDto,
        duration: PlanDurationDto,
        currency: Currency,
        apply_discount: bool = True,
    ) -> PriceDetailsDto:
        if self.context:
            duration = self.context.plan.get_duration(duration.days) or duration
        if duration.free:
            return self.calculate(user, Decimal(0), currency, False)
        if (
            apply_discount
            and self.get_effective_discount(user) >= 100
            and not any(p.currency == currency for p in duration.prices)
        ):
            fallback = next((p.price for p in duration.prices), Decimal(0))
            return self.calculate(user, fallback, currency)
        return self.calculate(
            user, duration.get_price(currency), currency, apply_discount, days=duration.days
        )

    def parse_price(self, input_price: str, currency: Currency) -> Decimal:
        logger.debug(f"Parsing input price '{input_price}' for currency '{currency}'")

        try:
            price = Decimal(input_price.strip())
        except InvalidOperation:
            raise ValueError(f"Invalid numeric format provided for price: '{input_price}'")

        if price < 0:
            raise ValueError(f"Negative price provided: '{input_price}'")
        if price == 0:
            return Decimal(0)

        final_price = self.apply_currency_rules(price, currency)
        logger.debug(f"Parsed price '{final_price}' after applying currency rules")
        return final_price

    def apply_payment_markup(
        self, pricing: PriceDetailsDto, currency: Currency, percent: Decimal
    ) -> PriceDetailsDto:
        if pricing.is_free or not percent:
            return pricing
        plan_amount = pricing.amount_for_plan
        total = self.apply_currency_rules(plan_amount * (1 + percent / 100), currency)
        return replace(
            pricing,
            plan_amount=plan_amount,
            method_markup_percent=percent,
            final_amount=total,
        )

    def apply_currency_rules(self, amount: Decimal, currency: Currency) -> Decimal:
        logger.debug(f"Applying currency rules for amount '{amount}' and currency '{currency}'")

        if self.context and (
            currency in self.context.book.rates
            or any(k.startswith(f"{self.context.plan.id}/") for k in self.context.book.bases)
            and currency == self.context.book.anchor
        ):
            return rounded(amount, rate_for(self.context.book, currency))
        match currency:
            case Currency.XTR | Currency.RUB:
                amount = amount.to_integral_value(rounding=ROUND_DOWN)
                min_amount = Decimal(1)
            case _:
                amount = amount.quantize(Decimal("0.01"))
                amount = Decimal(f"{amount.normalize():f}")
                min_amount = Decimal("0.01")

        if amount < min_amount:
            logger.debug(f"Amount '{amount}' less than min '{min_amount}', adjusting")
            amount = min_amount

        logger.debug(f"Final amount after currency rules: '{amount}'")
        return amount

from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Protocol

from src.application.dto import PlanDto, PlanPriceDto, SubscriptionDto, UserDto
from src.application.dto.price_book import PriceBook, Rate
from src.core.enums import Currency, PurchaseType
from src.core.exceptions import PriceNotFoundError

ZERO = Decimal(0)


def rate_for(book: PriceBook, currency: Currency) -> Rate:
    if currency == book.anchor:
        return book.rates.get(currency, Rate(Decimal(1), currency != Currency.USD))
    if currency not in book.rates:
        raise PriceNotFoundError(f"No conversion rate for {currency}")
    return book.rates[currency]


def convert(book: PriceBook, amount: Decimal, source: Currency, target: Currency) -> Decimal:
    if source == target or not amount:
        return amount
    return amount * rate_for(book, target).value / rate_for(book, source).value


def rounded(value: Decimal, rate: Rate, *, charm: bool = False) -> Decimal:
    if value <= 0:
        return ZERO
    step = Decimal(1) if rate.integer else Decimal("0.01")
    amount = value.quantize(step, rounding=ROUND_HALF_UP)
    if charm and rate.ending is not None:
        end = step * rate.ending
        period = step * 100
        amount = ((amount - end) / period).to_integral_value(rounding=ROUND_CEILING) * period + end
    return max(step, amount)


def price_matrix(
    book: PriceBook, base: Decimal, pins: dict[Currency, Decimal]
) -> dict[Currency, Decimal]:
    result = {}
    for currency in Currency:
        if not base:
            result[currency] = ZERO
        elif currency in pins and currency != book.anchor:
            result[currency] = pins[currency]
        elif currency == book.anchor or currency in book.rates:
            rate = rate_for(book, currency)
            result[currency] = rounded(base * rate.value, rate, charm=True)
    return result


def project_plan(book: PriceBook, plan: PlanDto) -> PlanDto:
    durations = []
    for duration in plan.durations:
        key = f"{plan.id}/{duration.days}"
        if duration.free or key not in book.bases:
            durations.append(duration)
            continue
        pins = {
            c: book.pins[f"{key}/{c.value}"] for c in Currency if f"{key}/{c.value}" in book.pins
        }
        prices = price_matrix(book, book.bases[key], pins)
        durations.append(
            replace(duration, prices=[PlanPriceDto(currency=c, price=v) for c, v in prices.items()])
        )
    return replace(plan, durations=durations)


def paid_since(book: PriceBook, now: datetime) -> datetime | None:
    if not book.months:
        return book.counted_since
    year, m = divmod(now.year * 12 + now.month - 1 - book.months, 12)
    start = now.replace(year=year, month=m + 1, day=min(now.day, monthrange(year, m + 1)[1]))
    return max(start, book.counted_since or start)


@dataclass(frozen=True)
class Segment:
    start: datetime
    days: int
    paid: Decimal
    currency: Currency


def remaining(
    segments: list[Segment],
    sub: SubscriptionDto,
    now: datetime,
    traffic_left: Decimal | None = None,
) -> dict[Currency, Decimal]:
    if sub.is_trial or sub.expire_at <= now or sub.grace_until:
        return {}
    cursor = sub.expire_at
    amounts: dict[Currency, Decimal] = {}
    for item in sorted(segments, key=lambda s: s.start + timedelta(days=s.days), reverse=True):
        if not item.days:
            if not sub.is_unlimited:
                continue
            share = Decimal(1)
        else:
            stop = min(cursor, item.start + timedelta(days=item.days))
            cursor = min(cursor, item.start)
            seconds = int((stop - max(item.start, now)).total_seconds())
            if seconds <= 0:
                continue
            share = Decimal(seconds) / Decimal(86400 * item.days)
        amounts[item.currency] = amounts.get(item.currency, ZERO) + share * item.paid
    if traffic_left is not None and not sub.is_unlimited and segments:
        start = min(s.start for s in segments)
        time_left = Decimal((sub.expire_at - now).total_seconds()) / Decimal(
            max(1, (sub.expire_at - start).total_seconds())
        )
        factor = min(Decimal(1), traffic_left / time_left)
        amounts = {k: v * factor for k, v in amounts.items()}
    return amounts


@dataclass(frozen=True)
class QuoteContext:
    book: PriceBook
    plan: PlanDto
    sale: int
    loyalty: int
    markup: int
    old: SubscriptionDto | None
    amounts: dict[Currency, Decimal]

    def credit(self, price: Decimal, currency: Currency, days: int) -> tuple[Decimal, int]:
        if not self.old or not price or not self.amounts or self.old.is_unlimited != (days == 0):
            return ZERO, 0
        amount = sum((convert(self.book, v, c, currency) for c, v in self.amounts.items()), ZERO)
        if days:
            return ZERO, int(amount * days / price)
        return min(price, amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), 0


class PricingSource(Protocol):
    async def load(self, user: UserDto, plan: PlanDto, kind: PurchaseType) -> QuoteContext: ...
    async def lock(self, user_id: int, plan_id: int) -> tuple[UserDto, PlanDto]: ...

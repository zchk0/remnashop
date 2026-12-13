import re
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from src.application.common import Interactor
from src.application.common.dao import PlanDao, SettingsDao, UserDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.application.dto.price_book import Addon, PriceBook, Rate, Sale
from src.application.services.price_book import price_matrix, rate_for
from src.application.services.pricing import PricingService
from src.application.use_cases.promocode.commands.manage import CreatePromocode, CreatePromocodeDto
from src.core.enums import Currency, PaymentGatewayType, PromocodeRewardType, PurchaseType
from src.core.utils.time import shop_zone


def number(raw: str, minimum: int = 1, maximum: int = 2**31 - 1) -> int:
    result = int(raw)
    if not minimum <= result <= maximum:
        raise ValueError
    return result


def amount(raw: str) -> Decimal:
    if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,8})?", raw):
        raise ValueError
    result = Decimal(raw.replace(",", "."))
    if result <= 0:
        raise ValueError
    return result


def date(raw: str, zone: ZoneInfo) -> datetime | None:
    if raw == "-":
        return None
    dt = datetime.fromisoformat(raw)
    return dt if dt.tzinfo else dt.replace(tzinfo=zone)


def sale_rule(args: list[str], zone: ZoneInfo) -> Sale:
    discount, start, end, limit = args
    starts, ends = date(start, zone), date(end, zone)
    if starts and ends and ends <= starts:
        raise ValueError
    return Sale(number(discount, 1, 100), starts, ends, None if limit == "-" else number(limit))


def configure_loyalty(book: PriceBook, args: list[str], zone: ZoneInfo) -> None:
    if args == ["off"]:
        book.tiers = []
        book.counted_since = book.months = None
        return
    since, months, *levels = args
    if not levels:
        raise ValueError
    book.counted_since = date(since, zone)
    book.months = None if months == "-" else number(months, 1, 1200)
    tiers: list[tuple[Decimal, int]] = []
    for level in levels:
        threshold, percent = level.split("=")
        t, p = amount(threshold), number(percent, 1, 100)
        if tiers and (t <= tiers[-1][0] or p <= tiers[-1][1]):
            raise ValueError
        tiers.append((t, p))
    book.tiers = tiers


def pins(book: PriceBook, values: list[str]) -> dict[Currency, Decimal]:
    result: dict[Currency, Decimal] = {}
    for pair in values:
        name, raw = pair.split("=")
        currency = Currency(name.upper())
        value = amount(raw)
        if currency == book.anchor or currency in result:
            raise ValueError
        if value != value.quantize(
            Decimal(1) if rate_for(book, currency).integer else Decimal("0.01")
        ):
            raise ValueError
        result[currency] = value
    return result


def configure_currency(book: PriceBook, args: list[str]) -> None:
    name, value, mode, ending = args
    cur = Currency(name.upper())
    rate = amount(value)
    if (
        (cur == book.anchor and rate != 1)
        or mode not in ("int", "cent")
        or (cur == Currency.XTR and mode != "int")
    ):
        raise ValueError
    book.rates[cur] = Rate(rate, mode == "int", None if ending == "-" else number(ending, 0, 99))


def change_book(book: PriceBook, raw: str, zone: ZoneInfo) -> PriceBook:  # noqa: C901
    updated = deepcopy(book)
    cmd, *args = raw.split()
    if cmd == "sale":
        plan, *rule = args
        key = str(number(plan))
        if rule == ["off"]:
            updated.sales.pop(key, None)
        else:
            updated.sales[key] = sale_rule(rule, zone)
    elif cmd == "markup":
        user, percent = args
        key = str(number(user))
        if percent == "0":
            updated.markups.pop(key, None)
        else:
            updated.markups[key] = number(percent, 1, 500)
    elif cmd == "exclude":
        user, flag = args
        uid = number(user)
        updated.excluded = sorted(
            (set(updated.excluded) - {uid}) | ({uid} if number(flag, 0, 1) else set())
        )
    elif cmd == "loyalty":
        configure_loyalty(updated, args, zone)
    elif cmd == "credit":
        (mode,) = args
        if mode not in ("off", "on", "traffic"):
            raise ValueError
        updated.credit = mode != "off"
        updated.traffic_cap = mode == "traffic"
    elif cmd == "anchor":
        (currency,) = args
        if book.bases or book.addons or book.tiers or book.credit:
            raise ValueError
        updated.anchor = Currency(currency.upper())
        updated.rates = {}
    elif cmd == "rate":
        configure_currency(updated, args)
    elif cmd == "base":
        plan, days, *rest = args
        key = f"{number(plan)}/{number(days, 0)}"
        updated.pins = {k: v for k, v in updated.pins.items() if not k.startswith(key + "/")}
        if rest == ["off"]:
            updated.bases.pop(key, None)
        else:
            base, *values = rest
            updated.bases[key] = amount(base)
            for currency, price in pins(updated, values).items():
                updated.pins[f"{key}/{currency.value}"] = price
    elif cmd == "addon":
        key, *rest = args
        if not re.fullmatch("[a-zA-Z0-9_-]{1,30}", key):
            raise ValueError
        if rest == ["off"]:
            updated.addons.pop(key, None)
        else:
            kind, count, base, *values = rest
            if kind not in ("traffic", "devices"):
                raise ValueError
            updated.addons[key] = Addon(
                kind, number(count, 1, 1000000), amount(base), pins(updated, values)
            )
    else:
        raise ValueError
    if updated.tiers or updated.credit or updated.bases or updated.addons:
        for cur in Currency:
            if cur != updated.anchor and cur not in updated.rates:
                raise ValueError("Missing currency rate")
    return updated


class ConfigurePricing(Interactor[str, str]):
    required_permission = Permission.REMNASHOP_PLAN_EDITOR

    def __init__(
        self,
        uow: UnitOfWork,
        settings: SettingsDao,
        plans: PlanDao,
        users: UserDao,
        pricing: PricingService,
        promos: CreatePromocode,
    ) -> None:
        self.uow, self.settings, self.plans, self.users = uow, settings, plans, users
        self.pricing, self.promos = pricing, promos

    async def _execute(self, actor: UserDto, data: str) -> str:
        cmd, *args = data.split()
        if cmd == "quote":
            return await self.preview(args)
        if cmd == "gift":
            key, code = args
            addon = (await self.settings.get_fresh()).extra.price_book.addons[key]
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,32}", code):
                raise ValueError
            created = await self.promos(
                actor,
                CreatePromocodeDto(
                    code=code,
                    reward_type=PromocodeRewardType(addon.kind.upper()),
                    reward=addon.amount,
                    max_activations=1,
                ),
            )
            return created.code
        async with self.uow:
            settings = await self.settings.get_fresh(for_update=True)
            updated = change_book(
                settings.extra.price_book, data, shop_zone(settings.notifications.shop_timezone)
            )
            if cmd in {"markup", "exclude"} and not await self.users.get_by_id(number(args[0])):
                raise ValueError
            if cmd in {"sale", "base"}:
                plan = await self.plans.get_by_id(number(args[0]))
                if not plan:
                    raise ValueError
                if cmd == "base":
                    duration = plan.get_duration(number(args[1], 0))
                    if not duration or duration.free:
                        raise ValueError
            settings.extra.price_book = updated
            await self.settings.update(settings)
            await self.uow.commit()
        if cmd == "addon" and args[0] in updated.addons:
            item = updated.addons[args[0]]
            return " · ".join(
                f"{c.value} {v}"
                for c, v in price_matrix(updated, item.base, item.overrides).items()
            )
        return "✓ " + cmd

    async def preview(self, args: list[str]) -> str:
        buyer, plan_id, days, kind, *method = args
        user = await self.users.get_by_id(number(buyer))
        plan = await self.plans.get_by_id(number(plan_id))
        if not user or not plan:
            raise ValueError
        duration = plan.get_duration(number(days, 0))
        if not duration:
            raise ValueError
        service = await self.pricing.prepare(user, plan, PurchaseType(kind.upper()))
        extra = (await self.settings.get_fresh()).extra
        lines = []
        for currency in Currency:
            if method:
                gateway = PaymentGatewayType(method[0].upper())
                if currency != Currency.from_gateway_type(gateway):
                    continue
            projected = service.projected(plan).get_duration(duration.days)
            if not projected or not any(p.currency == currency for p in projected.prices):
                continue
            q = service.calculate_for_duration(user, duration, currency, not plan.is_trial)
            if method:
                q = service.apply_payment_markup(
                    q,
                    currency,
                    extra.payment_markup_for(gateway, method[1] if len(method) > 1 else None),
                )
            lines.append(
                f"{currency.value}  {q.original_amount} − {q.change_credit}"
                f" → −{q.plan_discount_percent}% → −{q.discount_percent}% ({q.discount_source})"
                f" → +{q.method_markup_percent}% = {q.final_amount} [+{q.credit_days} d]"
            )
        if not lines:
            raise ValueError
        return "\n".join(lines)

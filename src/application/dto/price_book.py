from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from src.core.enums import Currency


@dataclass(frozen=True)
class Rate:
    value: Decimal
    integer: bool
    ending: int | None = None


@dataclass(frozen=True)
class Sale:
    percent: int
    starts: datetime | None = None
    ends: datetime | None = None
    limit: int | None = None

    def active(self, now: datetime, used: int = 0) -> int:
        if self.starts and now < self.starts or self.ends and now >= self.ends:
            return 0
        return 0 if self.limit and used >= self.limit else self.percent


@dataclass(frozen=True)
class Addon:
    kind: str
    amount: int
    base: Decimal
    overrides: dict[Currency, Decimal] = field(default_factory=dict)


@dataclass(kw_only=True)
class PriceBook:
    anchor: Currency = Currency.RUB
    rates: dict[Currency, Rate] = field(default_factory=dict)
    # Only these plan/duration pairs opt into conversion. All other list prices stay pinned.
    bases: dict[str, Decimal] = field(default_factory=dict)
    pins: dict[str, Decimal] = field(default_factory=dict)
    sales: dict[str, Sale] = field(default_factory=dict)
    markups: dict[str, int] = field(default_factory=dict)
    excluded: list[int] = field(default_factory=list)
    tiers: list[tuple[Decimal, int]] = field(default_factory=list)
    counted_since: datetime | None = None
    months: int | None = None
    credit: bool = False
    traffic_cap: bool = False
    addons: dict[str, Addon] = field(default_factory=dict)

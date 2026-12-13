from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from src.core.enums import Currency

from .base import BaseDto, TimestampMixin, TrackableMixin


@dataclass(kw_only=True)
class AdLinkDto(BaseDto, TrackableMixin, TimestampMixin):
    name: str = ""
    code: str = ""
    is_active: bool = True
    allow_bot: bool = True
    allow_webcabinet: bool = True
    cost: Decimal = Decimal(0)
    cost_currency: Currency = Currency.RUB
    revenue_share_percent: Decimal = Decimal(0)
    promocode_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class AdLinkRevenue:
    payments: int
    revenue: dict[Currency, Decimal]


@dataclass(frozen=True, kw_only=True)
class AdLinkStatsDto(AdLinkRevenue):
    registrations: int
    trials: int
    buyers: int
    trial_buyers: int
    bot: int
    web: int
    free_trials: int
    paid_trials: int
    flag_only: int
    daily: dict[date, int]

    @property
    def reg_to_trial_rate(self) -> float:
        return round(self.trials / self.registrations * 100, 1) if self.registrations else 0.0

    @property
    def reg_to_buy_rate(self) -> float:
        if not self.registrations:
            return 0.0
        return round(self.buyers / self.registrations * 100, 1)

    @property
    def trial_to_buy_rate(self) -> float:
        if not self.trials:
            return 0.0
        return round(self.trial_buyers / self.trials * 100, 1)

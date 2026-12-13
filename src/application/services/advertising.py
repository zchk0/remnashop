from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.application.dto import AdLinkDto
from src.application.dto.ad_link import AdLinkRevenue
from src.application.dto.price_book import PriceBook
from src.application.services.price_book import convert
from src.core.config import AppConfig
from src.core.exceptions import PriceNotFoundError


def cabinet_url(config: AppConfig, key: Literal["ref", "ad"], code: str) -> str:
    if not config.web_enabled or not code:
        return ""
    base = config.web_cabinet_url.strip()
    try:
        parts = urlsplit(base)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
            or any(c.isspace() for c in base)
        ):
            return ""
    except ValueError:
        return ""
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("ref", "ad")
    ]
    query.append((key, code))
    return urlunsplit(parts._replace(path=parts.path or "/", query=urlencode(query)))


def cents(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CampaignTotals:
    revenue: Decimal
    share: Decimal
    cost: Decimal
    cpa: Decimal | None
    roi: Decimal | None


def partner_share(revenue: Decimal, percent: Decimal) -> Decimal:
    return cents(revenue * percent / 100)


def campaign_totals(
    link: AdLinkDto, sales: AdLinkRevenue, book: PriceBook, buyers: int = 0
) -> CampaignTotals | None:
    try:
        gross = cents(
            sum(
                (
                    convert(book, value, currency, book.anchor)
                    for currency, value in sales.revenue.items()
                ),
                Decimal(0),
            )
        )
        fixed = convert(book, link.cost, link.cost_currency, book.anchor)
    except PriceNotFoundError:
        return None
    share = partner_share(gross, link.revenue_share_percent)
    cost = cents(fixed + share)
    return CampaignTotals(
        gross,
        share,
        cost,
        cents(cost / buyers) if buyers else None,
        cents((gross - cost) * 100 / cost) if cost else None,
    )

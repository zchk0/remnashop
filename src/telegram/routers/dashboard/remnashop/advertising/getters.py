from datetime import date
from decimal import Decimal
from html import escape
from typing import Any

from adaptix import Retort
from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.common import BotService
from src.application.common.dao import AdLinkDao, SettingsDao
from src.application.dto import AdLinkDto
from src.application.dto.ad_link import AdLinkRevenue
from src.application.dto.price_book import PriceBook
from src.application.services.advertising import cabinet_url, campaign_totals, partner_share
from src.application.use_cases.ad_link.queries.list import GetAdLinks
from src.application.use_cases.ad_link.queries.stats import (
    AdLinkPeriod,
    GetAdLinkPayout,
    GetAdLinkStats,
)
from src.core.config import AppConfig
from src.core.constants import USER_KEY


@inject
async def links_getter(
    dialog_manager: DialogManager,
    get_ad_links: FromDishka[GetAdLinks],
    **kwargs: Any,
) -> dict[str, Any]:
    user = dialog_manager.middleware_data[USER_KEY]
    links = await get_ad_links(user)
    return {
        "links": [
            {"id": lnk.id, "name": lnk.name, "code": lnk.code, "is_active": int(lnk.is_active)}
            for lnk in links
        ],
    }


@inject
async def configurator_getter(
    dialog_manager: DialogManager,
    bot_service: FromDishka[BotService],
    config: AppConfig,
    settings_dao: FromDishka[SettingsDao],
    retort: FromDishka[Retort],
    **kwargs: Any,
) -> dict[str, Any]:
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    is_edit = bool(raw and link.id)

    link_url = await bot_service.get_ad_link_url(link.code) if link.code and link.allow_bot else ""
    web = (
        cabinet_url(config, "ad", link.code)
        if link.allow_webcabinet and (await settings_dao.get()).access.can_register(invited=True)
        else ""
    )

    return {
        "name": escape(link.name),
        "web_url": web if len(web) <= 256 else "",
        "can_delete": is_edit
        and not link.is_active
        and dialog_manager.dialog_data.get("saved_link", {}).get("is_active") is False,
        "cost": f"{link.cost:.2f} {link.cost_currency.value}",
        "share": f"{link.revenue_share_percent:.2f}",
        "code": link.code or "0",
        "is_active": int(link.is_active),
        "allow_bot": int(link.allow_bot),
        "allow_webcabinet": int(link.allow_webcabinet),
        "is_edit": is_edit,
        "link_url": link_url,
        "promo_id": link.promocode_id or "—",
    }


@inject
async def name_getter(
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    **kwargs: Any,
) -> dict[str, Any]:
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    return {"name": escape(link.name)}


@inject
async def code_getter(
    dialog_manager: DialogManager,
    retort: FromDishka[Retort],
    **kwargs: Any,
) -> dict[str, Any]:
    raw = dialog_manager.dialog_data.get(AdLinkDto.__name__)
    link = retort.load(raw, AdLinkDto) if raw else AdLinkDto(name="", code="")
    return {"code": link.code or "0"}


def financial_fields(
    link: AdLinkDto, sales: AdLinkRevenue, book: PriceBook, buyers: int = 0
) -> dict[str, Any]:
    totals = campaign_totals(link, sales, book, buyers)

    def money(value: Decimal | None) -> str:
        return f"{value:.2f} {book.anchor.value}" if value is not None else "—"

    return {
        "name": escape(link.name),
        "payments": sales.payments,
        "share": f"{link.revenue_share_percent:.2f}",
        "revenue": " · ".join(
            f"{value:.2f} {currency.value}" for currency, value in sales.revenue.items()
        )
        or "0",
        "payout": money(totals.share)
        if totals
        else " · ".join(
            f"{partner_share(value, link.revenue_share_percent):.2f} {currency.value}"
            for currency, value in sales.revenue.items()
        )
        or "0",
        "gross": money(totals.revenue if totals else None),
        "cost": money(totals.cost if totals else None),
        "cpa": money(totals.cpa if totals else None),
        "roi": f"{totals.roi:.2f}%" if totals and totals.roi is not None else "—",
        "missing_rate": int(totals is None),
    }


@inject
async def stats_getter(
    dialog_manager: DialogManager,
    get_stats: FromDishka[GetAdLinkStats],
    links: FromDishka[AdLinkDao],
    settings_dao: FromDishka[SettingsDao],
    retort: FromDishka[Retort],
    **kwargs: Any,
) -> dict[str, Any]:
    user = dialog_manager.middleware_data[USER_KEY]
    draft = retort.load(dialog_manager.dialog_data[AdLinkDto.__name__], AdLinkDto)
    link = await links.get_by_id(draft.id)
    if link is None:
        return {"available": False, "missing_rate": False}
    stats = await get_stats(user, link.id)
    book = (await settings_dao.get()).extra.price_book
    return {
        "available": True,
        **financial_fields(link, stats, book, stats.buyers),
        "registrations": stats.registrations,
        "bot": stats.bot,
        "web": stats.web,
        "unknown": stats.registrations - stats.bot - stats.web,
        "trials": stats.trials,
        "free": stats.free_trials,
        "paid": stats.paid_trials,
        "other": stats.trials - stats.free_trials - stats.paid_trials,
        "flag_only": stats.flag_only,
        "buyers": stats.buyers,
        "reg_to_trial_rate": stats.reg_to_trial_rate,
        "reg_to_buy_rate": stats.reg_to_buy_rate,
        "trial_to_buy_rate": stats.trial_to_buy_rate,
        "daily": " · ".join(
            f"{day:%d.%m.%y} × {count}" for day, count in list(stats.daily.items())[:7]
        )
        or "—",
    }


@inject
async def payout_getter(
    dialog_manager: DialogManager,
    get_payout: FromDishka[GetAdLinkPayout],
    links: FromDishka[AdLinkDao],
    settings_dao: FromDishka[SettingsDao],
    retort: FromDishka[Retort],
    **kwargs: Any,
) -> dict[str, Any]:
    draft = retort.load(dialog_manager.dialog_data[AdLinkDto.__name__], AdLinkDto)
    link = await links.get_by_id(draft.id)
    if not link:
        return {"available": False, "missing_rate": False}
    start, end = map(date.fromisoformat, dialog_manager.dialog_data["period"])
    sales = await get_payout(
        dialog_manager.middleware_data[USER_KEY], AdLinkPeriod(link.id, start, end)
    )
    settings = await settings_dao.get()
    return {
        **financial_fields(link, sales, settings.extra.price_book),
        "available": True,
        "period": f"{start:%d.%m.%Y} – {end:%d.%m.%Y}",
        "zone": settings.notifications.shop_timezone,
    }

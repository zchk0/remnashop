import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fluent_compiler.bundle import FluentBundle
from fluentogram.translator import FluentTranslator
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.application.dto import AdLinkDto, AdLinkStatsDto, SettingsDto, UserDto
from src.application.dto.ad_link import AdLinkRevenue
from src.application.dto.price_book import PriceBook, Rate
from src.application.services.advertising import cabinet_url, campaign_totals, partner_share
from src.application.use_cases.ad_link.commands.manage import validate_finances
from src.application.use_cases.ad_link.queries.stats import AdLinkPeriod
from src.application.use_cases.misc.commands.menu_editor import CycleReferralPosition
from src.application.use_cases.user.commands.profile_edit import ResetOwnReferralCode
from src.application.use_cases.user.commands.registration import GetOrCreateUser, GetOrCreateUserDto
from src.core.constants import USER_KEY
from src.core.enums import Currency, Locale
from src.core.exceptions import CooldownError
from src.infrastructure.database.dao.ad_link import AdLinkDaoImpl
from src.infrastructure.database.models import AdLink, Transaction
from src.infrastructure.di.providers.retort import RetortProvider
from src.infrastructure.services.translator import TranslatorRunnerImpl
from src.telegram.routers.dashboard.remnashop.advertising.getters import (
    configurator_getter,
    stats_getter,
)
from src.telegram.routers.menu.getters import invite_getter


def test_browser_links_require_enabled_valid_cabinet():
    cfg = SimpleNamespace(
        web_enabled=True, web_cabinet_url="https://shop.test/login?lang=ru&ad=prev#login"
    )
    assert cabinet_url(cfg, "ref", "a+b") == "https://shop.test/login?lang=ru&ref=a%2Bb#login"
    cfg.web_cabinet_url = "https://shop.test"
    assert cabinet_url(cfg, "ad", "old") == "https://shop.test/?ad=old"
    cfg.web_enabled = False
    assert not cabinet_url(cfg, "ref", "old")
    cfg.web_enabled = True
    for url in ("", "http://shop.test", "https://bad host", "https://[", "https://user@shop.test"):
        cfg.web_cabinet_url = url
        assert not cabinet_url(cfg, "ref", "old")


def test_costs_cpa_roi_and_missing_rate():
    link = AdLinkDto(cost=Decimal("10"), revenue_share_percent=Decimal("10"))
    sales = AdLinkRevenue(
        payments=3, revenue={Currency.USD: Decimal("1"), Currency.RUB: Decimal(100)}
    )
    assert campaign_totals(link, sales, PriceBook(), 2) is None
    book = PriceBook(rates={Currency.USD: Rate(Decimal("0.01"), False)})
    totals = campaign_totals(link, sales, book, 2)
    assert (totals.revenue, totals.share, totals.cost, totals.cpa, totals.roi) == (
        200,
        20,
        30,
        15,
        Decimal("566.67"),
    )
    assert partner_share(Decimal("0.05"), Decimal("10")) == Decimal("0.01")
    empty = campaign_totals(AdLinkDto(), AdLinkRevenue(payments=0, revenue={}), book)
    assert empty.cpa is None and empty.roi is None


@pytest.mark.parametrize(
    ("cost", "share"),
    [("-1", "90"), ("1", "100.01"), ("NaN", "0"), ("Infinity", "1"), ("1", "1.111")],
)
def test_invalid_campaign_inputs(cost, share):
    with pytest.raises(ValueError):
        validate_finances(Decimal(cost), Decimal(share))


def test_inverted_period():
    with pytest.raises(ValueError):
        AdLinkPeriod(1, date(2026, 1, 2), date(2026, 1, 1))


async def test_reset_checks_fresh_user_under_lock():
    actor = UserDto(id=4, name="user", referral_code="old")
    current = UserDto(
        id=4, name="user", referral_code="new", referral_code_reset_at=datetime.now(UTC)
    )
    users = AsyncMock()
    users.get_by_id.return_value = current
    settings = SettingsDto()
    settings.extra.referral_reset.enabled = True
    settings.extra.referral_reset.cooldown_hours = 24
    reset = ResetOwnReferralCode(
        AsyncMock(), users, Mock(), SimpleNamespace(get=AsyncMock(return_value=settings))
    )
    with pytest.raises(CooldownError):
        await reset._execute(actor, None)
    users.lock_for_update.assert_awaited_once_with(actor.id)
    users.update.assert_not_awaited()
    assert actor.referral_code == "old"


@pytest.fixture
async def campaign_db():
    dsn = os.environ.get("EARNING_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set EARNING_TEST_DATABASE_URL to an isolated PostgreSQL database")
    engine = create_async_engine(dsn)
    try:
        async with engine.connect() as conn:
            schema = "campaign_test_" + uuid4().hex
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            for ddl in (
                "CREATE TABLE settings(notifications jsonb)",
                """INSERT INTO settings VALUES ('{"shop_timezone": "Asia/Novosibirsk"}')""",
                "CREATE TABLE promocodes(id int primary key)",
                "CREATE TABLE users(id int primary key, ad_link_id int, ad_link_channel text, "
                "is_trial_available bool default false, created_at timestamptz default now(), "
                "updated_at timestamptz)",
                "CREATE TABLE subscriptions(user_id int, is_trial bool, "
                "free_trial bool, created_at timestamptz default '2026-01-01 00:00:00+00')",
            ):
                await conn.execute(text(ddl))
            # The transaction model creates the existing currency enum.
            await conn.run_sync(Transaction.__table__.create)
            await conn.run_sync(AdLink.__table__.create, checkfirst=True)
            await conn.execute(
                text(
                    "INSERT INTO users(id,ad_link_id,ad_link_channel) "
                    "VALUES (1,1,'BOT'),(2,1,'WEBCABINET'),(3,1,NULL),(4,1,NULL),(5,2,'BOT')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO subscriptions(user_id,is_trial,free_trial) "
                    "VALUES (1,true,true),(1,true,true),(1,false,NULL),(2,true,false),(4,true,NULL)"
                )
            )
            async with AsyncSession(conn) as session:
                retort = RetortProvider().get_retort()
                conversion = RetortProvider().get_conversion_retort(retort, Mock())
                dao = AdLinkDaoImpl(session, retort, conversion)
                first = await dao.create(
                    AdLinkDto(
                        name="Campaign",
                        code="old",
                        cost=Decimal("10.55"),
                        revenue_share_percent=Decimal("1.50"),
                    )
                )
                assert first.id == 1 and first.cost_currency is Currency.RUB
                assert first.cost == Decimal("10.55") and first.revenue_share_percent == Decimal(
                    "1.50"
                )
                await dao.create(AdLinkDto(name="Other", code="other", is_active=False))
                yield session, dao
    finally:
        await engine.dispose()


async def test_campaign_funnel_payment_dates_and_delete(campaign_db):
    session, dao = campaign_db
    first = datetime(2026, 12, 10, 17, tzinfo=UTC)

    async def pay(
        user,
        price,
        *,
        trial=False,
        unit="RUB",
        status="COMPLETED",
        test=False,
        issued=False,
        settled=None,
        at=first,
    ):
        await session.execute(
            insert(Transaction).values(
                payment_id=uuid4(),
                user_id=user,
                status=status,
                is_test=test,
                issued_by=1 if issued else None,
                paid_after_issue_at=settled,
                created_at=at,
                purchase_type="NEW",
                gateway_type="PLATEGA",
                currency=unit,
                pricing={"final_amount": str(price)},
                plan_snapshot={"is_trial": trial},
            )
        )

    await pay(1, 100)
    await pay(1, 10, at=first + timedelta(days=1))
    await pay(2, "1.15", trial=True, unit="USD")
    await pay(3, 50, issued=True, settled=first, at=first - timedelta(days=1))
    await pay(4, 200, issued=True)
    await pay(4, 200, status="REFUNDED")
    await pay(4, 200, test=True)
    await pay(4, 0)
    await pay(5, 200)
    stats = await dao.get_stats(1)
    assert (stats.registrations, stats.bot, stats.web, sum(stats.daily.values())) == (4, 1, 1, 4)
    assert (stats.trials, stats.free_trials, stats.paid_trials, stats.flag_only) == (3, 1, 1, 1)
    assert (stats.buyers, stats.trial_buyers, stats.payments) == (2, 1, 4)
    assert (stats.reg_to_trial_rate, stats.reg_to_buy_rate, stats.trial_to_buy_rate) == (
        75,
        50,
        33.3,
    )
    assert stats.revenue == {Currency.RUB: 160, Currency.USD: Decimal("1.15")}
    day = date(2026, 12, 11)
    payout = await dao.get_revenue(1, day, day)
    assert payout.payments == 3 and payout.revenue[Currency.RUB] == 150
    assert not await dao.delete(1)
    await session.execute(text("UPDATE ad_links SET is_active=false WHERE id=1"))
    assert await dao.delete(1)
    assert not await dao.delete(1)
    assert (await dao.get_stats(1)).registrations == 0
    assert (
        await session.scalar(
            text("select count(*) from users where ad_link_id is null and ad_link_channel is null")
        )
        == 4
    )
    assert await session.scalar(text("select count(*) from transactions")) == 9
    assert (await dao.get_stats(2)).buyers == 1


@pytest.mark.parametrize("locale", ["ru", "en"])
async def test_campaign_dialog_uses_saved_terms_and_real_translations(locale):
    retort = RetortProvider().get_retort()
    bundle = FluentBundle.from_string(
        locale=locale,
        text="\n".join(
            path.read_text("utf-8")
            for path in sorted(Path("assets/translations", locale).glob("*.ftl"))
        ),
        use_isolating=False,
    )
    translator = TranslatorRunnerImpl(
        [FluentTranslator(locale=locale, translator=bundle)], retort=retort
    )
    link = AdLinkDto(
        id=4,
        name="Test & Test",
        code="old",
        cost=Decimal("10.50"),
        revenue_share_percent=Decimal(25),
    )
    actor = UserDto(id=1, name="Actor", referral_code="old", points=1)
    manager = SimpleNamespace(
        middleware_data={USER_KEY: actor}, dialog_data={"AdLinkDto": retort.dump(link)}
    )
    cfg = SimpleNamespace(
        web_enabled=True,
        web_cabinet_url="https://test.site",
        bot=SimpleNamespace(support_url=None, support_username=None),
    )
    settings = SettingsDto()
    settings_dao = SimpleNamespace(get=AsyncMock(return_value=settings))
    bot = AsyncMock()
    bot.get_ad_link_url.return_value = "https://t.me/test?start=ad_old"
    data = await configurator_getter.__dishka_orig_func__(
        dialog_manager=manager,
        bot_service=bot,
        config=cfg,
        settings_dao=settings_dao,
        retort=retort,
    )
    assert (
        data["web_url"] == "https://test.site/?ad=old"
        and data["link_url"]
        and not data["can_delete"]
    )
    assert "10.50 RUB" in translator.get("msg-ad-link-configurator", **data)
    stats = AdLinkStatsDto(
        registrations=1,
        trials=0,
        buyers=1,
        trial_buyers=0,
        revenue={Currency.RUB: Decimal(40)},
        bot=1,
        web=0,
        free_trials=0,
        paid_trials=0,
        flag_only=1,
        daily={},
        payments=1,
    )
    link.revenue_share_percent = Decimal(10)
    report = await stats_getter.__dishka_orig_func__(
        dialog_manager=manager,
        retort=retort,
        get_stats=AsyncMock(return_value=stats),
        links=SimpleNamespace(get_by_id=AsyncMock(return_value=link)),
        settings_dao=settings_dao,
    )
    rendered = translator.get("msg-ad-link-stats", **report)
    assert "4.00 RUB" in rendered and "14.50 RUB" in rendered and "ROI" in rendered
    assert "Telegram" in translator.get("btn-invite.position", channel="Telegram", position="top")
    args = {
        "dialog_manager": manager,
        "config": cfg,
        "user": actor,
        "bot_service": bot,
        "i18n": translator,
        "settings_dao": settings_dao,
        "referral_dao": AsyncMock(),
    }
    invites = await invite_getter.__dishka_orig_func__(**args)
    assert not invites["withdraw"]
    assert invites["cabinet_referral_url"] == "https://test.site/?ref=old"
    cfg.web_enabled = False
    cfg.bot.support_username = "support"
    bot.get_support_url = Mock(return_value="https://t.me/support")
    invites = await invite_getter.__dishka_orig_func__(**args)
    assert invites["withdraw"] and not invites["cabinet_referral_url"]


async def test_bot_preserves_first_registration_and_invite_positions():
    config = SimpleNamespace(
        bot=SimpleNamespace(owner_id=123), locales=[], default_locale=Locale.EN
    )
    users, links, settings = AsyncMock(), AsyncMock(), AsyncMock()
    register = GetOrCreateUser(AsyncMock(), users, settings, config, Mock(), Mock(), Mock(), links)
    request = GetOrCreateUserDto(10, None, "friend", None, ad_link_code="other")
    existing = register._create_user_dto(request, referral_code="old", ad_link_id=42)
    assert existing.ad_link_channel == "BOT"
    users.get_by_telegram_id.return_value = existing
    assert (await register.system(request)).ad_link_id == 42
    links.get_by_code.assert_not_awaited()

    retort = RetortProvider().get_retort()
    shop = SettingsDto()
    settings.get_fresh.return_value = shop
    cycle = CycleReferralPosition(AsyncMock(), settings)
    for position in ("bottom", "hidden", "top", "middle"):
        await cycle.system("web")
        menu = retort.load(retort.dump(shop.menu), type(shop.menu))
        assert menu.referral_web_position == position
        assert menu.referral_bot_position == "middle"

from datetime import UTC, date, datetime, time, timedelta
from typing import Optional

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from sqlalchemy import Date, Numeric, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import AdLinkDao
from src.application.dto import AdLinkDto, AdLinkStatsDto
from src.application.dto.ad_link import AdLinkRevenue
from src.infrastructure.database.models import AdLink
from src.infrastructure.database.models.subscription import Subscription
from src.infrastructure.database.models.transaction import Transaction
from src.infrastructure.database.models.user import User

from .settings import get_shop_zone
from .transaction import PAID_PURCHASE, RECEIVED_AT


class AdLinkDaoImpl(AdLinkDao):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort

        self._to_dto = self.conversion_retort.get_converter(AdLink, AdLinkDto)
        self._to_dto_list = self.conversion_retort.get_converter(list[AdLink], list[AdLinkDto])

    async def create(self, link: AdLinkDto) -> AdLinkDto:
        data = self.retort.dump(link)
        data.pop("id", None)
        # Pass typed NUMERIC/enum values to asyncpg even when the dialog codec uses strings.
        data.update(
            cost=link.cost,
            cost_currency=link.cost_currency,
            revenue_share_percent=link.revenue_share_percent,
        )
        db_link = AdLink(**data)
        self.session.add(db_link)
        await self.session.flush()
        logger.debug(f"AdLink '{link.name}' created with code '{link.code}'")
        return self._to_dto(db_link)

    async def get_by_id(self, link_id: int) -> Optional[AdLinkDto]:
        db_link = await self.session.get(AdLink, link_id)
        return self._to_dto(db_link) if db_link else None

    async def get_by_code(self, code: str) -> Optional[AdLinkDto]:
        stmt = select(AdLink).where(AdLink.code == code)
        db_link = await self.session.scalar(stmt)
        if db_link:
            logger.debug(f"AdLink with code '{code}' found")
        return self._to_dto(db_link) if db_link else None

    async def get_all(self) -> list[AdLinkDto]:
        stmt = select(AdLink).order_by(AdLink.created_at.desc())
        result = await self.session.scalars(stmt)
        db_links = list(result.all())
        logger.debug(f"Retrieved {len(db_links)} ad links")
        return self._to_dto_list(db_links)

    async def update(self, link: AdLinkDto) -> Optional[AdLinkDto]:
        db_link = await self.session.get(AdLink, link.id)
        if not db_link:
            logger.warning(f"AdLink id={link.id} not found for update")
            return None
        for key, value in link.changed_data.items():
            if key in {
                "name",
                "code",
                "is_active",
                "allow_bot",
                "allow_webcabinet",
                "promocode_id",
                "cost",
                "cost_currency",
                "revenue_share_percent",
            }:
                setattr(db_link, key, value)
        await self.session.flush()
        await self.session.refresh(db_link)
        logger.debug(f"AdLink id={link.id} updated")
        return self._to_dto(db_link)

    async def delete(self, link_id: int) -> bool:
        paused = (
            select(AdLink.id)
            .where(AdLink.id == link_id, AdLink.is_active.is_(False))
            .with_for_update()
        )
        if await self.session.scalar(paused) is None:
            return False
        await self.session.execute(
            update(User)
            .where(User.ad_link_id == link_id)
            .values(
                ad_link_channel=None,
                ad_link_id=None,
            )
        )
        await self.session.execute(delete(AdLink).where(AdLink.id == link_id))
        return True

    async def get_revenue(
        self, link_id: int, start: date | None = None, end: date | None = None
    ) -> AdLinkRevenue:
        amount = Transaction.pricing["final_amount"].as_string().cast(Numeric)
        stmt = (
            select(Transaction.currency, func.count(), func.sum(amount))
            .join(User, User.id == Transaction.user_id)
            .where(User.ad_link_id == link_id, PAID_PURCHASE)
            .group_by(Transaction.currency)
            .order_by(Transaction.currency)
        )
        if start is not None and end is not None:
            zone = await get_shop_zone(self.session)
            first = datetime.combine(start, time.min, zone)
            after = datetime.combine(end + timedelta(days=1), time.min, zone)
            stmt = stmt.where(
                RECEIVED_AT >= first.astimezone(UTC), RECEIVED_AT < after.astimezone(UTC)
            )
        rows = (await self.session.execute(stmt)).all()
        return AdLinkRevenue(
            payments=sum(count for _, count, _ in rows),
            revenue={currency: total for currency, _, total in rows},
        )

    async def get_stats(self, link_id: int) -> AdLinkStatsDto:
        # Aggregate each history before joining. Several profiles or renewals still mean one buyer.
        profiles = (
            select(
                Subscription.user_id,
                func.min(Subscription.created_at).label("started"),
                func.bool_or(Subscription.free_trial).label("free"),
            )
            .join(User, User.id == Subscription.user_id)
            .where(User.ad_link_id == link_id, Subscription.is_trial.is_(True))
            .group_by(Subscription.user_id)
            .subquery()
        )
        trial_plan = Transaction.plan_snapshot["is_trial"].as_boolean()
        purchases = (
            select(
                Transaction.user_id,
                func.min(RECEIVED_AT).filter(trial_plan.is_(True)).label("trial"),
                func.max(RECEIVED_AT).filter(trial_plan.is_not(True)).label("regular"),
            )
            .join(User, User.id == Transaction.user_id)
            .where(User.ad_link_id == link_id, PAID_PURCHASE)
            .group_by(Transaction.user_id)
            .subquery()
        )
        started = func.least(profiles.c.started, purchases.c.trial)
        # Paid takes precedence if the same customer has tried both.
        paid = purchases.c.trial.is_not(None)
        day = func.timezone((await get_shop_zone(self.session)).key, User.created_at).cast(Date)
        stmt = (
            select(
                day.label("day"),
                func.count().label("registrations"),
                func.count().filter(User.ad_link_channel == "BOT").label("bot"),
                func.count().filter(User.ad_link_channel == "WEBCABINET").label("web"),
                func.count(started).label("trials"),
                func.count().filter(profiles.c.free.is_(True), ~paid).label("free_trials"),
                func.count().filter(paid).label("paid_trials"),
                func.count()
                .filter(started.is_(None), User.is_trial_available.is_(False))
                .label("flag_only"),
                func.count(purchases.c.regular).label("buyers"),
                func.count().filter(purchases.c.regular >= started).label("trial_buyers"),
            )
            .select_from(User)
            .outerjoin(profiles, profiles.c.user_id == User.id)
            .outerjoin(purchases, purchases.c.user_id == User.id)
            .where(User.ad_link_id == link_id)
            .group_by(day)
            .order_by(day.desc())
        )
        rows = (await self.session.execute(stmt)).mappings().all()
        revenue = await self.get_revenue(link_id)
        return AdLinkStatsDto(
            registrations=sum(row["registrations"] for row in rows),
            bot=sum(row["bot"] for row in rows),
            web=sum(row["web"] for row in rows),
            trials=sum(row["trials"] for row in rows),
            free_trials=sum(row["free_trials"] for row in rows),
            paid_trials=sum(row["paid_trials"] for row in rows),
            flag_only=sum(row["flag_only"] for row in rows),
            buyers=sum(row["buyers"] for row in rows),
            trial_buyers=sum(row["trial_buyers"] for row in rows),
            daily={row["day"]: row["registrations"] for row in rows},
            payments=revenue.payments,
            revenue=revenue.revenue,
        )

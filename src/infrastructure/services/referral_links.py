from dataclasses import dataclass

from loguru import logger
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import PromocodeDao, ReferralDao, SettingsDao, UserDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.dto import ReferralDto, UserDto
from src.core.enums import ReferralLevel, ReferralRewardType
from src.core.exceptions import PermissionDeniedError
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import Referral, ReferralReward


@dataclass(frozen=True)
class LinkPreview:
    child: int
    parent: int
    previous: int
    edge: int
    paid: int
    days: int
    points: int
    depth: int


class ReferralLinks:
    def __init__(
        self,
        session: AsyncSession,
        users: UserDao,
        referrals: ReferralDao,
        settings: SettingsDao,
        promos: PromocodeDao,
    ) -> None:
        self.session = session
        self.users = users
        self.referrals = referrals
        self.settings = settings
        self.promos = promos

    @staticmethod
    def authorize(actor: UserDto) -> None:
        if not PermissionPolicy.has_permission(actor, Permission.SETTINGS_REFERRAL):
            raise PermissionDeniedError

    async def configure(self, actor: UserDto, command: str) -> None:
        self.authorize(actor)
        settings = await self.settings.get_fresh(for_update=True)
        if command in ("days auto", "days bank"):
            settings.referral.bank_days = command == "days bank"
        elif command.startswith("block "):
            raw = command.removeprefix("block ").strip()
            ids = [] if raw == "-" else sorted(set(map(int, raw.split())))
            if any(not 0 < x <= 2147483647 for x in ids):
                raise ValueError
            settings.referral.blocked_bonus_plans = ids
        else:
            raise ValueError
        await self.settings.update(settings)
        await self.session.commit()

    async def preview(self, actor: UserDto, child: int, parent: int) -> LinkPreview:
        self.authorize(actor)
        if not 0 < child <= 2147483647 or not 0 <= parent <= 2147483647 or child == parent:
            raise ValueError
        if (
            not await self.users.get_by_id(child)
            or parent
            and not await self.users.get_by_id(parent)
        ):
            raise ValueError("Unknown user")
        existing = await self.referrals.get_by_referred_id(child)
        previous = existing.referrer.id if existing else 0
        if previous == parent or parent and not await self.referrals.can_attach(child, parent):
            raise ValueError("Invalid referral chain")
        depth = 0
        if parent:
            chain = await self.referrals.get_referral_chain(parent)
            depth = 1 + sum(item is not None for item in chain)
        edge = existing.id if existing else 0
        bonuses = await self.session.execute(
            select(ReferralReward.type, func.sum(ReferralReward.amount))
            .where(ReferralReward.referral_id == edge, ReferralReward.is_issued.is_(True))
            .group_by(ReferralReward.type)
        )
        totals = {kind: int(amount) for kind, amount in bonuses.tuples()}
        return LinkPreview(
            child,
            parent,
            previous,
            edge,
            await self.promos.paid_purchases(child),
            totals.get(ReferralRewardType.EXTRA_DAYS, 0),
            totals.get(ReferralRewardType.POINTS, 0),
            depth,
        )

    async def apply(self, actor: UserDto, shown: LinkPreview) -> None:
        self.authorize(actor)
        try:
            await self.referrals.lock_tree()
            if await self.preview(actor, shown.child, shown.parent) != shown:
                raise ValueError("Referral changed, preview again")
            if shown.edge:
                await self.session.execute(
                    update(Referral)
                    .where(Referral.id == shown.edge, Referral.detached_at.is_(None))
                    .values(detached_at=datetime_now())
                )
            if shown.parent:
                parent = await self.users.get_by_id(shown.parent)
                child = await self.users.get_by_id(shown.child)
                if not parent or not child:
                    raise ValueError("Unknown user")
                await self.referrals.create_referral(
                    ReferralDto(referrer=parent, referred=child, level=ReferralLevel(shown.depth))
                )
            await self.referrals.relevel(shown.child, shown.depth)
            await self.session.commit()
            logger.info(
                f"{actor.log} Changed referrer of {shown.child} "
                f"from {shown.previous} to {shown.parent}"
            )
        except Exception:
            await self.session.rollback()
            raise

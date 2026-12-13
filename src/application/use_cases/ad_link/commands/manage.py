from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from loguru import logger

from src.application.common import Cryptographer, Interactor
from src.application.common.dao import AdLinkDao
from src.application.common.policy import Permission, PermissionPolicy
from src.application.common.uow import UnitOfWork
from src.application.dto import AdLinkDto, UserDto
from src.core.enums import Currency


@dataclass(frozen=True)
class CreateAdLinkDto:
    name: str
    code: Optional[str] = None
    promocode_id: int | None = None
    allow_bot: bool = True
    allow_webcabinet: bool = True
    is_active: bool = True
    cost: Decimal = Decimal(0)
    cost_currency: Currency = Currency.RUB
    revenue_share_percent: Decimal = Decimal(0)


def validate_finances(cost: Decimal, share: Decimal) -> None:
    for value, maximum in ((cost, Decimal("999999999999.99")), (share, Decimal(100))):
        if (
            not value.is_finite()
            or not 0 <= value <= maximum
            or value != value.quantize(Decimal("0.01"))
        ):
            raise ValueError("Invalid campaign cost or percentage")


def validate_link(link: AdLinkDto | CreateAdLinkDto) -> None:
    validate_finances(link.cost, link.revenue_share_percent)
    if link.is_active and not (link.allow_bot or link.allow_webcabinet):
        raise ValueError("Select at least one channel")


class CreateAdLink(Interactor[CreateAdLinkDto, AdLinkDto]):
    required_permission = Permission.VIEW_ADVERTISING

    def __init__(
        self,
        uow: UnitOfWork,
        ad_link_dao: AdLinkDao,
        cryptographer: Cryptographer,
    ) -> None:
        self.uow = uow
        self.ad_link_dao = ad_link_dao
        self.cryptographer = cryptographer

    async def _execute(self, actor: UserDto, data: CreateAdLinkDto) -> AdLinkDto:
        validate_link(data)
        if data.promocode_id and not PermissionPolicy.has_permission(
            actor, Permission.MANAGE_PROMOCODE
        ):
            raise ValueError("Cannot assign a promocode")
        async with self.uow:

            async def persist(code: str) -> AdLinkDto:
                return await self.ad_link_dao.create(
                    AdLinkDto(
                        name=data.name,
                        code=code,
                        is_active=data.is_active,
                        allow_bot=data.allow_bot,
                        allow_webcabinet=data.allow_webcabinet,
                        promocode_id=data.promocode_id,
                        cost=data.cost,
                        cost_currency=data.cost_currency,
                        revenue_share_percent=data.revenue_share_percent,
                    )
                )

            if data.code:
                if await self.ad_link_dao.get_by_code(data.code):
                    raise ValueError(f"Ad link with code '{data.code}' already exists")
                created = await persist(data.code)
            else:
                created = await self.uow.persist_with_unique_code(
                    generate=lambda: self.cryptographer.generate_unique_code(
                        self.ad_link_dao.get_by_code
                    ),
                    persist=persist,
                    column="code",
                )
            await self.uow.commit()

        logger.info(
            f"Ad link '{data.name}' created with code '{created.code}' by {actor.remna_name}"
        )
        return created


@dataclass(frozen=True)
class UpdateAdLinkDto:
    link: AdLinkDto


class UpdateAdLink(Interactor[UpdateAdLinkDto, Optional[AdLinkDto]]):
    required_permission = Permission.VIEW_ADVERTISING

    def __init__(self, uow: UnitOfWork, ad_link_dao: AdLinkDao) -> None:
        self.uow = uow
        self.ad_link_dao = ad_link_dao

    async def _execute(self, actor: UserDto, data: UpdateAdLinkDto) -> Optional[AdLinkDto]:
        validate_link(data.link)
        async with self.uow:
            if "promocode_id" in data.link.changed_data and not PermissionPolicy.has_permission(
                actor, Permission.MANAGE_PROMOCODE
            ):
                raise ValueError("Cannot change a promocode")
            updated = await self.ad_link_dao.update(data.link)
            await self.uow.commit()

        if updated:
            logger.info(f"Ad link id={data.link.id} updated by {actor.log}")

        return updated


class DeleteAdLink(Interactor[int, bool]):
    required_permission = Permission.VIEW_ADVERTISING

    def __init__(self, uow: UnitOfWork, ad_link_dao: AdLinkDao) -> None:
        self.uow = uow
        self.ad_link_dao = ad_link_dao

    async def _execute(self, actor: UserDto, link_id: int) -> bool:
        async with self.uow:
            deleted = await self.ad_link_dao.delete(link_id)
            await self.uow.commit()

        if deleted:
            logger.info(f"Ad link id={link_id} deleted by {actor.log}")

        return deleted

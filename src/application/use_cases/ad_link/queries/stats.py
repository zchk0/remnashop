from dataclasses import dataclass
from datetime import date

from src.application.common import Interactor
from src.application.common.dao import AdLinkDao
from src.application.common.policy import Permission
from src.application.dto import AdLinkStatsDto, UserDto
from src.application.dto.ad_link import AdLinkRevenue


class GetAdLinkStats(Interactor[int, AdLinkStatsDto]):
    required_permission = Permission.VIEW_ADVERTISING

    def __init__(self, ad_link_dao: AdLinkDao) -> None:
        self.ad_link_dao = ad_link_dao

    async def _execute(self, actor: UserDto, link_id: int) -> AdLinkStatsDto:
        return await self.ad_link_dao.get_stats(link_id)


@dataclass(frozen=True)
class AdLinkPeriod:
    link_id: int
    start: date
    end: date

    def __post_init__(self) -> None:
        if not date.min < self.start <= self.end < date.max:
            raise ValueError("Invalid payment period")


class GetAdLinkPayout(Interactor[AdLinkPeriod, AdLinkRevenue]):
    required_permission = Permission.VIEW_ADVERTISING

    def __init__(self, ad_link_dao: AdLinkDao) -> None:
        self.ad_link_dao = ad_link_dao

    async def _execute(self, actor: UserDto, data: AdLinkPeriod) -> AdLinkRevenue:
        return await self.ad_link_dao.get_revenue(data.link_id, data.start, data.end)

from datetime import datetime
from typing import Protocol

from src.application.dto.statistics import UserYearlyStatsDto


class UserStatisticsDao(Protocol):
    async def get_yearly_stats(
        self, user_id: int, start: datetime, end: datetime
    ) -> UserYearlyStatsDto: ...

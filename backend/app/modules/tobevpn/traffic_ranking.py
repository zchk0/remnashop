import asyncio
from bisect import bisect_right
from dataclasses import dataclass
from time import monotonic
from typing import Final, Optional

from loguru import logger
from remnapy import RemnawaveSDK

from app.core.constants import TIME_1H, TIME_1M

_PAGE_SIZE: Final[int] = 250
_REFRESH_EVERY_S: Final[int] = 3 * TIME_1H
_RETRY_AFTER_S: Final[int] = TIME_1M
# nobody waits for a whole load, so a slow panel gets longer than a request would
_LOAD_TIMEOUT_S: Final[float] = 60.0
_FIRST_LOAD_WAIT_S: Final[float] = 3.0


@dataclass(frozen=True, kw_only=True)
class _TrafficSnapshot:
    totals_by_telegram_id: dict[int, int]
    sorted_totals: list[int]

    def percentile(self, telegram_id: int, lifetime_bytes: int) -> Optional[int]:
        population = len(self.sorted_totals)
        if not population:
            return None
        higher = population - bisect_right(self.sorted_totals, lifetime_bytes)
        own_total = self.totals_by_telegram_id.get(telegram_id)
        if own_total is None:
            population += 1
        elif own_total > lifetime_bytes:
            # the live total stands in for the customer's own older one
            higher -= 1
        return max(1, (higher * 100 + population - 1) // population)


class LifetimeTrafficRanking:
    """Lifetime traffic of every customer with Telegram, one snapshot per process."""

    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._snapshot: Optional[_TrafficSnapshot] = None
        self._refresh_after = 0.0
        self._refresh: Optional[asyncio.Task[None]] = None

    async def percentile(self, telegram_id: int, lifetime_bytes: int) -> Optional[int]:
        """Share of customers with more traffic, 1-100. None while nothing is loaded."""
        if self._refresh is None and monotonic() >= self._refresh_after:
            self._refresh = asyncio.create_task(self._run_refresh())
        if self._snapshot is None and self._refresh is not None:
            # unlike wait_for, leaves the shared load running when this request gives up
            await asyncio.wait({self._refresh}, timeout=_FIRST_LOAD_WAIT_S)
        if self._snapshot is None:
            return None
        return self._snapshot.percentile(telegram_id, lifetime_bytes)

    async def aclose(self) -> None:
        if self._refresh is not None:
            self._refresh.cancel()
            await asyncio.wait({self._refresh})

    async def _run_refresh(self) -> None:
        try:
            async with asyncio.timeout(_LOAD_TIMEOUT_S):
                self._snapshot = await self._load()
            self._refresh_after = monotonic() + _REFRESH_EVERY_S
        except Exception as error:
            # the message may quote the panel's answer, credentials included
            logger.warning("Lifetime traffic ranking not refreshed: {}", type(error).__name__)
            self._refresh_after = monotonic() + _RETRY_AFTER_S
        finally:
            self._refresh = None

    async def _load(self) -> _TrafficSnapshot:
        totals: dict[int, int] = {}
        cursor: Optional[int] = None
        while True:
            page = await self._remnawave_sdk.users.get_users_stream(size=_PAGE_SIZE, cursor=cursor)
            for user in page.users:
                if user.telegram_id is not None and user.telegram_id > 0:
                    totals[user.telegram_id] = totals.get(user.telegram_id, 0) + int(
                        user.lifetime_used_traffic_bytes
                    )
            if not page.has_more or page.next_cursor is None:
                return _TrafficSnapshot(
                    totals_by_telegram_id=totals, sorted_totals=sorted(totals.values())
                )
            cursor = int(page.next_cursor)

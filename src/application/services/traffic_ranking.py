from asyncio import Lock, timeout
from bisect import bisect_right
from dataclasses import dataclass
from time import monotonic

from loguru import logger

from src.application.common import Remnawave
from src.core.constants import TIME_1H, TIME_1M


@dataclass(frozen=True)
class _LifetimeTrafficSnapshot:
    totals_by_telegram_id: dict[int, int]
    sorted_totals: list[int]


class LifetimeTrafficRanking:
    def __init__(self, remnawave: Remnawave) -> None:
        self._remnawave = remnawave
        self._snapshot: _LifetimeTrafficSnapshot | None = None
        self._refresh_after = 0.0
        self._refresh_lock = Lock()

    async def get_percentile(self, telegram_id: int, lifetime_bytes: int) -> int | None:
        if monotonic() >= self._refresh_after:
            async with self._refresh_lock:
                if monotonic() >= self._refresh_after:
                    await self._refresh()

        snapshot = self._snapshot
        if snapshot is None or not snapshot.sorted_totals:
            return None

        population = len(snapshot.sorted_totals)
        higher = population - bisect_right(snapshot.sorted_totals, lifetime_bytes)
        cached_total = snapshot.totals_by_telegram_id.get(telegram_id)
        if cached_total is None:
            population += 1
        elif cached_total > lifetime_bytes:
            # Use the caller's live total in place of its cached total.
            higher -= 1
        return max(1, (higher * 100 + population - 1) // population)

    async def _refresh(self) -> None:
        try:
            async with timeout(20):
                self._snapshot = await self._load_snapshot()
        except Exception as error:
            logger.warning("Could not refresh lifetime traffic ranking ({})", type(error).__name__)
            self._refresh_after = monotonic() + TIME_1M
        else:
            self._refresh_after = monotonic() + 3 * TIME_1H

    async def _load_snapshot(self) -> _LifetimeTrafficSnapshot:
        totals: dict[int, int] = {}
        seen_panel_ids: set[int] = set()
        offset = 0
        while users := await self._remnawave.get_all_users(
            limit=250, offset=offset, telegram_linked_only=True
        ):
            previous_count = len(seen_panel_ids)
            for user in users:
                if user.id in seen_panel_ids:
                    continue
                seen_panel_ids.add(user.id)
                if user.telegram_id is not None and user.telegram_id > 0:
                    telegram_id = user.telegram_id
                    totals[telegram_id] = totals.get(telegram_id, 0) + int(
                        user.lifetime_used_traffic_bytes
                    )
            if len(seen_panel_ids) == previous_count:
                raise RuntimeError("Panel user pagination did not advance")
            offset += len(users)

        return _LifetimeTrafficSnapshot(totals, sorted(totals.values()))

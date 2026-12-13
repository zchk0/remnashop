"""Taskiq stream delivery with renewable ownership. One group per shop queue."""

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import suppress
from functools import partial
from uuid import uuid4

from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from taskiq import AckableMessage
from taskiq_redis import RedisStreamBroker

RECLAIM_MS = 300_000
HEARTBEAT = 60
MAX_DELIVERIES = 5
MAX_HOLD = 6 * 3600

# Check ownership and mutate in one operation. A late worker must never acknowledge
# or take back a message that another worker has already reclaimed.
_OWNED = """
local p = redis.call('XPENDING', KEYS[1], ARGV[1], ARGV[3], ARGV[3], 1)
if #p == 0 or p[1][2] ~= ARGV[2] then return 0 end
if ARGV[4] == 'renew' then
    redis.call('XCLAIM', KEYS[1], ARGV[1], ARGV[2], 0, ARGV[3], 'JUSTID')
    return 1
end
if ARGV[4] ~= 'ack' then
    local entry = redis.call('XRANGE', KEYS[1], ARGV[3], ARGV[3])
    if #entry > 0 then
        redis.call('XADD', KEYS[2], '*', 'source_id', ARGV[3], 'reason', ARGV[4],
                   'deliveries', p[1][4], unpack(entry[1][2]))
    end
end
return redis.call('XACK', KEYS[1], ARGV[1], ARGV[3])
"""


class AckedStreamBroker(RedisStreamBroker):
    def __init__(self, url: str) -> None:
        super().__init__(
            url,
            consumer_id="0",
            idle_timeout=RECLAIM_MS,
            xread_count=10,
            unacknowledged_batch_size=10,
            maxlen=None,
        )
        self._held: dict[bytes, float] = {}
        self._finishing: dict[bytes, str] = {}
        self._cursor: bytes = b"0-0"
        self._maintenance: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        if self.is_worker_process:
            self.consumer_name = str(uuid4())
        await super().startup()
        if self.is_worker_process:
            self._maintenance = asyncio.create_task(self._maintain())

    async def shutdown(self) -> None:
        if self._maintenance:
            self._maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await self._maintenance
        await super().shutdown()

    async def _owned(self, redis: Redis, key: bytes, action: str) -> None:
        result = await redis.eval(  # type: ignore[misc]
            _OWNED,
            2,
            self.queue_name,
            self.queue_name + ":dead",
            self.consumer_group_name,
            self.consumer_name,
            key,
            action,
        )
        if not result or action != "renew":
            self._held.pop(key, None)
            self._finishing.pop(key, None)
        if result and action not in ("ack", "renew"):
            logger.error(f"Task {key!r} quarantined: {action}")

    async def _finish(self, key: bytes, action: str = "ack") -> None:
        self._finishing[key] = action
        try:
            async with Redis(connection_pool=self.connection_pool) as redis:
                await self._owned(redis, key, action)
        except Exception:
            logger.exception(f"Task {key!r} confirmation deferred to heartbeat")

    async def _tick(self, redis: Redis) -> None:
        for key, since in list(self._held.items()):
            action = self._finishing.get(key) or (
                "timeout" if time.monotonic() - since > MAX_HOLD else "renew"
            )
            await self._owned(redis, key, action)
        # Keep the oldest pending ID, all newer pending entries and the entire unread tail.
        groups = await redis.xinfo_groups(self.queue_name)
        if len(groups) != 1 or groups[0]["name"] != self.consumer_group_name.encode():
            return
        pending = await redis.xpending(self.queue_name, self.consumer_group_name)
        oldest = pending["min"] if pending["pending"] else groups[0]["last-delivered-id"]
        if oldest and oldest != b"0-0":
            await redis.xtrim(self.queue_name, minid=oldest, approximate=False)

    async def _maintain(self) -> None:
        async with Redis(connection_pool=self.connection_pool) as redis:
            while True:
                await asyncio.sleep(HEARTBEAT)
                try:
                    await self._tick(redis)
                except Exception:
                    logger.exception("Cannot renew Taskiq stream leases")

    async def _read(self, redis: Redis) -> list[tuple[bytes, dict[bytes, bytes]]]:
        result = await redis.xautoclaim(
            self.queue_name,
            self.consumer_group_name,
            self.consumer_name,
            self.idle_timeout,
            start_id=self._cursor,
            count=self.unacknowledged_batch_size,
        )
        self._cursor = result[0]
        batch = []
        for key, fields in result[1]:
            pending = await redis.xpending_range(
                self.queue_name, self.consumer_group_name, key, key, 1
            )
            if not pending or pending[0]["consumer"] != self.consumer_name.encode():
                continue
            if pending[0]["times_delivered"] > MAX_DELIVERIES:
                await self._owned(redis, key, "attempts")
            else:
                batch.append((key, fields))
        fresh = await redis.xreadgroup(
            self.consumer_group_name,
            self.consumer_name,
            {self.queue_name: ">"},
            count=self.count,
            block=None if batch else self.block,
        )
        for _, entries in fresh:
            batch.extend(entries)
        return batch

    async def listen(self) -> AsyncGenerator[AckableMessage, None]:
        async with Redis(connection_pool=self.connection_pool) as redis:
            while True:
                try:
                    batch = await self._read(redis)
                except ResponseError as exc:
                    if "NOGROUP" not in str(exc):
                        raise
                    self._held.clear()
                    self._finishing.clear()
                    self._cursor = b"0-0"
                    await self._declare_consumer_group()
                    await asyncio.sleep(1)
                    continue
                self._held.update((key, time.monotonic()) for key, _ in batch)
                for key, fields in batch:
                    if key not in self._held:
                        continue
                    data = fields.get(b"data")
                    if not data:
                        await self._finish(key, "empty")
                        continue
                    try:
                        name = self.formatter.loads(data).task_name
                    except Exception:
                        await self._finish(key, "malformed")
                        continue
                    if self.find_task(name) is None:
                        await self._finish(key, "unknown")
                        continue
                    yield AckableMessage(data=data, ack=partial(self._finish, key))

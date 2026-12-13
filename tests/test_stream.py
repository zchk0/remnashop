import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import orjson
import pytest
from fakeredis.aioredis import FakeRedis
from redis.asyncio import Redis

from scripts.copy_taskiq_retries import copy_retries
from src.core.config.redis import RedisConfig
from src.infrastructure.taskiq.stream import AckedStreamBroker


def test_separate_taskiq_dsn_and_legacy_default():
    config = RedisConfig(host="example.org", queue_dsn=None)
    assert config.taskiq_dsn == config.dsn
    isolated = RedisConfig(host="example.org", queue_dsn="redis://localhost:6380/1")
    assert isolated.taskiq_dsn.endswith(":6380/1")
    assert isolated.dsn != isolated.taskiq_dsn


async def test_offline_copy_preserves_overdue_and_future_without_duplicates():
    async with FakeRedis() as source, FakeRedis() as target:
        for i in (-30, 60):
            moment = datetime.now(UTC) + timedelta(minutes=i)
            await source.set(
                "test:data:" + str(i),
                orjson.dumps({"schedule_id": str(i), "task_name": "payment", "time": moment}),
            )
        await source.set("test:unrelated", b"irrelevant")
        assert await copy_retries(source, target, apply=False, prefix="test") == 2
        assert await target.dbsize() == 0
        for _ in range(2):
            assert await copy_retries(source, target, apply=True, prefix="test") == 2
        assert await source.dbsize() == 3
        assert await target.dbsize() == 4
        for key in await target.keys("test:time:*"):
            assert await target.llen(key) == 1
        await source.xgroup_create("taskiq", "taskiq", id="0", mkstream=True)
        await source.xadd("taskiq", {"data": "unread"})
        with pytest.raises(RuntimeError):
            await copy_retries(source, target, apply=True, prefix="test")
        await source.xreadgroup("taskiq", "old", {"taskiq": ">"})
        with pytest.raises(RuntimeError):
            await copy_retries(source, target, apply=True, prefix="test")


@pytest.fixture
async def streams():
    dsn = os.environ.get("TASKIQ_TEST_REDIS_URL")
    if not dsn:
        pytest.skip("Set TASKIQ_TEST_REDIS_URL to an isolated Redis 6.2+")
    key = "rs-test:" + uuid4().hex
    async with Redis.from_url(dsn) as redis:
        brokers = [AckedStreamBroker(dsn), AckedStreamBroker(dsn)]
        for broker in brokers:
            broker.queue_name = key
            broker.block = 40
            broker.idle_timeout = 100
            broker.task(task_name="example")(example)
        try:
            yield redis, *brokers
        finally:
            for broker in brokers:
                await broker.shutdown()
            await redis.delete(key, key + ":dead")


async def example(value: int) -> int:
    return value


async def test_task_queued_before_start_reclaimed_after_crash_and_late_ack_ignored(streams):
    redis, old, new = streams
    await old.find_task("example").kiq(1)
    await old.startup()
    await new.startup()
    message = await asyncio.wait_for(anext(old.listen()), 2)
    assert (await redis.xpending(old.queue_name, "taskiq"))["pending"] == 1
    await asyncio.sleep(0.15)
    repeat = await asyncio.wait_for(anext(new.listen()), 2)
    assert repeat.data == message.data
    await message.ack()
    assert (await redis.xpending(old.queue_name, "taskiq"))["pending"] == 1
    await repeat.ack()
    assert not (await redis.xpending(old.queue_name, "taskiq"))["pending"]


async def test_heartbeat_preserves_live_task_and_trim_keeps_unread_tail(streams):
    redis, broker, other = streams
    await broker.startup()
    await broker.find_task("example").kiq(3)
    message = await asyncio.wait_for(anext(broker.listen()), 2)
    await asyncio.sleep(0.13)
    await broker._tick(redis)
    assert await other._read(redis) == []
    for _ in range(3):
        await broker.find_task("example").kiq(4)
    await broker._tick(redis)
    assert await redis.xlen(broker.queue_name) == 4
    await message.ack()
    assert len(await other._read(redis)) == 3


async def test_bad_message_quarantined_without_blocking_next_task(streams):
    redis, broker, _ = streams
    await broker.startup()
    await redis.xadd(broker.queue_name, {"data": "bad"})
    await broker.find_task("example").kiq(2)
    message = await asyncio.wait_for(anext(broker.listen()), 2)
    await message.ack()
    assert await redis.xlen(broker.queue_name + ":dead") == 1
    assert not (await redis.xpending(broker.queue_name, "taskiq"))["pending"]

"""Offline cutover of scheduled payment checks. The source is never modified."""

import argparse
import asyncio
from datetime import UTC, datetime

import orjson
from redis.asyncio import Redis

from src.core.config.redis import RedisConfig

PREFIX = "remnashop-platega-payment-retry"


async def require_drained(source: Redis) -> None:
    if not await source.exists("taskiq"):
        return
    groups = await source.xinfo_groups("taskiq")
    if len(groups) != 1 or groups[0]["name"] != b"taskiq" or groups[0]["pending"]:
        raise RuntimeError("Drain the Taskiq consumer group first")
    cursor = groups[0]["last-delivered-id"].decode()
    if await source.xrange("taskiq", min="(" + cursor, count=1):
        raise RuntimeError("The old stream still contains unread tasks")


async def snapshot(source: Redis, prefix: str) -> dict[bytes, bytes]:
    entries = {}
    async for key in source.scan_iter(match=prefix + ":data:*"):
        raw = await source.get(key)
        if not raw:
            raise RuntimeError("Source changed during copy")
        obj = orjson.loads(raw)
        if (
            not obj.get("time")
            or not obj.get("schedule_id")
            or not obj.get("task_name")
            or key != (prefix + ":data:" + obj["schedule_id"]).encode()
        ):
            raise ValueError("Unexpected retry data")
        entries[key] = raw
    return entries


async def copy_retries(source: Redis, target: Redis, *, apply: bool, prefix: str = PREFIX) -> int:
    await require_drained(source)
    entries = await snapshot(source, prefix)
    existing = await snapshot(target, prefix)
    if any(entries.get(k) != v for k, v in existing.items()):
        raise RuntimeError("Target has conflicting schedules")
    if await target.exists("taskiq"):
        raise RuntimeError("Use a fresh queue storage before launching the new services")
    if not apply:
        return len(entries)
    # Rebuild time buckets from actual schedule data, including overdue checks.
    for key, raw in entries.items():
        obj = orjson.loads(raw)
        moment = datetime.fromisoformat(obj["time"])
        moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        bucket = prefix + ":time:" + moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")
        schedule_id = obj["schedule_id"]
        async with target.pipeline(transaction=True) as pipe:
            pipe.set(key, raw, nx=True)
            pipe.lrem(bucket, 0, schedule_id)
            pipe.rpush(bucket, schedule_id)
            await pipe.execute()
    if entries != await snapshot(source, prefix) or entries != await snapshot(target, prefix):
        raise RuntimeError("Schedule verification failed. Do not switch queues")
    await require_drained(source)
    return len(entries)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Copy and verify schedules")
    args = parser.parse_args()
    settings = RedisConfig()
    if settings.taskiq_dsn == settings.dsn:
        parser.error("Set REDIS_QUEUE_DSN to an empty staging Redis instance")
    async with (
        Redis.from_url(settings.dsn) as source,
        Redis.from_url(settings.taskiq_dsn) as target,
    ):
        count = await copy_retries(source, target, apply=args.apply)
        print("Verified copies" if args.apply else "Schedules to copy", count)  # noqa: T201


if __name__ == "__main__":
    asyncio.run(main())

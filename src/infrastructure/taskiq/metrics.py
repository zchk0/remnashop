import asyncio
from typing import Any

from loguru import logger
from prometheus_client import CollectorRegistry, Gauge, Histogram, start_http_server
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqMessage, TaskiqResult
from taskiq.abc.middleware import TaskiqMiddleware
from taskiq_redis import RedisStreamBroker

from src.core.config import AppConfig
from src.infrastructure.metrics import register_db_pool_metrics

_POLL_INTERVAL = 15
_POLL_TIMEOUT = 3


class WorkerMetrics(TaskiqMiddleware):
    def __init__(self) -> None:
        super().__init__()
        self.registry = CollectorRegistry()
        self.duration = Histogram(
            "remnashop_taskiq_task_duration_seconds",
            "Taskiq execution time by task and outcome",
            ("task_name", "outcome"),
            registry=self.registry,
        )
        self.queue_depth = Gauge(
            "remnashop_taskiq_queue_depth",
            "Unread and unacknowledged Taskiq messages",
            registry=self.registry,
        )
        self.stream_length = Gauge(
            "remnashop_taskiq_stream_length",
            "Taskiq Redis stream length including acknowledged messages",
            registry=self.registry,
        )
        self.scheduled_retries = Gauge(
            "remnashop_taskiq_scheduled_retries",
            "Pending Taskiq retries in the delayed schedule",
            registry=self.registry,
        )
        for gauge in (self.queue_depth, self.stream_length, self.scheduled_retries):
            gauge.set(float("nan"))

    def post_execute(self, message: TaskiqMessage, result: TaskiqResult[Any]) -> None:
        task = message.task_name if self.broker.find_task(message.task_name) else "unknown"
        outcome = "error" if result.is_err else "success"
        self.duration.labels(task, outcome).observe(result.execution_time)

    async def serve(
        self, config: AppConfig, engine: AsyncEngine, broker: RedisStreamBroker, retry_prefix: str
    ) -> None:
        register_db_pool_metrics(engine, self.registry)
        try:
            server, thread = start_http_server(
                config.metrics_port, addr=config.metrics_bind, registry=self.registry
            )
        except OSError as error:
            logger.warning(f"Taskiq metrics listener unavailable: {error}")
            return
        try:
            async with Redis.from_url(config.redis.taskiq_dsn, decode_responses=True) as redis:
                await self.poll(redis, broker.queue_name, broker.consumer_group_name, retry_prefix)
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            await asyncio.to_thread(thread.join)

    async def poll(self, redis: Redis, queue: str, group: str, retry_prefix: str) -> None:
        while True:
            try:
                async with asyncio.timeout(_POLL_TIMEOUT):
                    await self.sample(redis, queue, group, retry_prefix)
            except Exception:
                for gauge in (self.queue_depth, self.stream_length, self.scheduled_retries):
                    gauge.set(float("nan"))
                logger.debug("Unable to sample Taskiq metrics from Redis")
            await asyncio.sleep(_POLL_INTERVAL)

    async def sample(self, redis: Redis, queue: str, group: str, retry_prefix: str) -> None:
        groups = await redis.xinfo_groups(queue)
        active = next((item for item in groups if item["name"] in (group, group.encode())), None)
        if active is None or active.get("lag") is None:
            self.queue_depth.set(float("nan"))
        else:
            self.queue_depth.set(active["lag"] + active["pending"])
        self.stream_length.set(await redis.xlen(queue))
        count = 0
        async for _ in redis.scan_iter(match=f"{retry_prefix}:data:*", count=1000):
            count += 1
        self.scheduled_retries.set(count)


async def stop_worker_metrics(task: asyncio.Task[None]) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Taskiq metrics listener failed")

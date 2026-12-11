import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aiogram import Dispatcher
from prometheus_client import CollectorRegistry
from sqlalchemy.ext.asyncio import create_async_engine
from taskiq import TaskiqResult

from src.core.config import AppConfig
from src.infrastructure.metrics import register_db_pool_metrics
from src.infrastructure.services import HealthService
from src.infrastructure.taskiq.metrics import WorkerMetrics
from src.web.app import get_app


@pytest.mark.parametrize("enabled", [False, True])
async def test_http_metrics_are_opt_in_and_label_routes_not_user_paths(enabled):
    app = get_app(AppConfig.get().model_copy(update={"metrics_enabled": enabled}), Dispatcher())

    @app.get("/sample/{identifier}")
    async def sample(identifier: str):
        return {"result": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/sample/private-token")).status_code == 200
        assert (await client.get("/unknown/private-token")).status_code == 404
        response = await client.get("/metrics")

    if enabled:
        assert response.status_code == 200
        assert "/sample/{identifier}" in response.text
        assert "remnashop_http_requests_total" in response.text
        assert "remnashop_http_request_duration_seconds" in response.text
        assert "private-token" not in response.text
        assert "/unknown" not in response.text
    else:
        assert response.status_code == 404


async def test_readiness_and_existing_health_return_503_for_slow_dependencies(monkeypatch):
    app = get_app(AppConfig.get(), Dispatcher())
    redis = SimpleNamespace(ping=AsyncMock(return_value=True))
    execute = AsyncMock()

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(execute=execute)

    service = HealthService(SimpleNamespace(connect=connect, pool=object()), redis)

    @app.middleware("http")
    async def supply_dependencies(request, call_next):
        request.state.dishka_container = SimpleNamespace(get=AsyncMock(return_value=service))
        return await call_next(request)

    monkeypatch.setattr("src.infrastructure.services.health._CHECK_TIMEOUT_SECONDS", 0.02)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/readyz")).json() == {"status": "ok"}

        async def unresponsive():
            await asyncio.Event().wait()

        redis.ping.side_effect = unresponsive
        ready = await client.get("/readyz")
        health = await client.get("/health")
    assert ready.status_code == health.status_code == 503
    assert ready.json() == {"status": "degraded"}


async def test_pool_and_worker_metrics_use_their_own_registries():
    engine = create_async_engine("postgresql+asyncpg://postgres@localhost/test", pool_size=7)
    worker = WorkerMetrics()
    api = CollectorRegistry()
    try:
        register_db_pool_metrics(engine, api)
        register_db_pool_metrics(engine, worker.registry)
        assert api.get_sample_value("remnashop_db_pool_size") == 7
        assert worker.registry.get_sample_value("remnashop_db_pool_checked_out") == 0
        assert api.get_sample_value("remnashop_taskiq_queue_depth") is None

        async def scan_iter(**kwargs):
            assert kwargs["match"] == "retry:data:*"
            for key in ("first", "second"):
                yield key

        redis = SimpleNamespace(
            xinfo_groups=AsyncMock(return_value=[{"name": "worker", "lag": 4, "pending": 2}]),
            xlen=AsyncMock(return_value=54),
            scan_iter=scan_iter,
        )
        await worker.sample(redis, "queue", "worker", "retry")
        assert worker.registry.get_sample_value("remnashop_taskiq_queue_depth") == 6
        assert worker.registry.get_sample_value("remnashop_taskiq_stream_length") == 54
        assert worker.registry.get_sample_value("remnashop_taskiq_scheduled_retries") == 2
        worker.set_broker(SimpleNamespace(find_task=Mock(return_value=True)))
        worker.post_execute(
            SimpleNamespace(task_name="run_job"),
            TaskiqResult(is_err=True, return_value=None, execution_time=0.1),
        )
        assert (
            worker.registry.get_sample_value(
                "remnashop_taskiq_task_duration_seconds_count",
                {"task_name": "run_job", "outcome": "error"},
            )
            == 1
        )
    finally:
        await engine.dispose()

import asyncio

from dishka import AsyncContainer
from dishka.integrations.aiogram import setup_dishka as setup_aiogram_dishka
from dishka.integrations.taskiq import setup_dishka as setup_taskiq_dishka
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import RedisStreamBroker

from src.application.common import EventSubscriber, TranslatorHub
from src.core.config import AppConfig
from src.core.logger import setup_logger
from src.infrastructure.di import create_taskiq_container
from src.infrastructure.services import NotificationWorker
from src.telegram.dispatcher import get_bg_manager_factory, get_dispatcher, setup_worker_dispatcher

from .broker import PLATEGA_RETRY_SCHEDULE_PREFIX, broker
from .metrics import WorkerMetrics, stop_worker_metrics


def worker() -> RedisStreamBroker:
    setup_logger(AppConfig.get())

    config = AppConfig.get()
    dispatcher = get_dispatcher(config)
    bg_manager_factory = get_bg_manager_factory(dispatcher)

    setup_worker_dispatcher(dispatcher)

    container = create_taskiq_container(config, bg_manager_factory)
    broker.add_dependency_context({AsyncContainer: container})

    setup_taskiq_dishka(container, broker)
    setup_aiogram_dishka(container, dispatcher, auto_inject=True)
    metrics = WorkerMetrics() if config.metrics_enabled else None
    metrics_task: asyncio.Task[None] | None = None
    if metrics is not None:
        broker.with_middlewares(metrics)

    @broker.on_event(TaskiqEvents.WORKER_STARTUP)
    async def startup(state: TaskiqState) -> None:
        nonlocal metrics_task
        # Prepare translations before tasks start opening database connections.
        await container.get(TranslatorHub)

        event_bus = await container.get(EventSubscriber)
        event_bus.set_container_factory(lambda: container)
        event_bus.autodiscover()

        notification_worker = await container.get(NotificationWorker)
        notification_worker.set_container_factory(lambda: container)
        if metrics is not None:
            engine = await container.get(AsyncEngine)
            metrics_task = asyncio.create_task(
                metrics.serve(config, engine, broker, PLATEGA_RETRY_SCHEDULE_PREFIX)
            )

    @broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
    async def shutdown(state: TaskiqState) -> None:
        if metrics_task is not None:
            await stop_worker_metrics(metrics_task)
        event_bus = await container.get(EventSubscriber)
        await event_bus.shutdown()
        notification_worker = await container.get(NotificationWorker)
        await notification_worker.shutdown()

    return broker

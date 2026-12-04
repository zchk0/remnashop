from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource

from src.core.config import AppConfig
from src.core.logger import setup_logger

from .broker import broker, platega_payment_retry_source


def scheduler() -> TaskiqScheduler:
    setup_logger(AppConfig.get())

    scheduler = TaskiqScheduler(
        broker=broker,
        sources=[LabelScheduleSource(broker), platega_payment_retry_source],
    )

    return scheduler

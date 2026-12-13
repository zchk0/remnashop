from typing import Any

from taskiq import AsyncResultBackend, SmartRetryMiddleware
from taskiq.serializers import ORJSONSerializer
from taskiq_redis import ListRedisScheduleSource, RedisAsyncResultBackend, RedisStreamBroker

from src.core.config import AppConfig
from src.core.exceptions import PaymentCheckUnavailableError
from src.infrastructure.taskiq.middlewares import ErrorMiddleware
from src.infrastructure.taskiq.stream import AckedStreamBroker

PLATEGA_RETRY_SCHEDULE_PREFIX = "remnashop-platega-payment-retry"


def create_broker(config: AppConfig) -> RedisStreamBroker:
    result_backend: AsyncResultBackend[Any] = RedisAsyncResultBackend(
        redis_url=config.redis.taskiq_dsn,
        keep_results=False,
        result_ex_time=3600,
    )

    broker = AckedStreamBroker(url=config.redis.taskiq_dsn).with_result_backend(result_backend)

    return broker


broker = create_broker(config=AppConfig.get())
platega_payment_retry_source = ListRedisScheduleSource(
    AppConfig.get().redis.taskiq_dsn,
    prefix=PLATEGA_RETRY_SCHEDULE_PREFIX,
    serializer=ORJSONSerializer(),
)

broker.with_middlewares(
    *(
        ErrorMiddleware(),
        SmartRetryMiddleware(
            default_retry_count=5,
            default_delay=15,
            use_jitter=True,
            use_delay_exponent=True,
            max_delay_exponent=120,
        ),
        SmartRetryMiddleware(
            default_retry_count=5,
            default_retry_label=True,
            default_delay=15,
            use_jitter=True,
            use_delay_exponent=True,
            max_delay_exponent=120,
            schedule_source=platega_payment_retry_source,
            types_of_exceptions=(PaymentCheckUnavailableError,),
        ),
    )
)

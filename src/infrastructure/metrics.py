from time import perf_counter

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"})
_PROBE_PATHS = frozenset({"/metrics", "/health", "/health/details", "/readyz"})


def register_db_pool_metrics(engine: AsyncEngine, registry: CollectorRegistry) -> None:
    pool = engine.pool
    if not isinstance(pool, QueuePool):
        return
    for metric, description, read in (
        ("size", "Configured SQLAlchemy pool size", pool.size),
        ("checked_in", "Idle database connections", pool.checkedin),
        ("checked_out", "Database connections in use", pool.checkedout),
        ("overflow", "Open database connections above pool size", lambda: max(pool.overflow(), 0)),
    ):
        Gauge(f"remnashop_db_pool_{metric}", description, registry=registry).set_function(read)


class HttpMetricsMiddleware:
    def __init__(self, app: ASGIApp, registry: CollectorRegistry) -> None:
        self.app = app
        self.requests = Counter(
            "remnashop_http_requests_total",
            "HTTP requests by route, method and status class",
            ("handler", "method", "status"),
            registry=registry,
        )
        self.duration = Histogram(
            "remnashop_http_request_duration_seconds",
            "Time spent handling HTTP requests",
            ("handler", "method"),
            registry=registry,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        status = 500

        async def send_with_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            route = getattr(scope.get("route"), "path_format", None)
            if route and route not in _PROBE_PATHS:
                # Only registered templates can become labels. Paths may contain
                # subscription tokens and other user-controlled values.
                method = scope["method"] if scope["method"] in _METHODS else "OTHER"
                self.requests.labels(route, method, f"{status // 100}xx").inc()
                self.duration.labels(route, method).observe(perf_counter() - started)

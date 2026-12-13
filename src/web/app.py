from aiogram import Dispatcher
from fastapi import Depends, FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, Response
from loguru import logger
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from starlette.middleware.cors import CORSMiddleware

from src.__version__ import __version__
from src.core.config import AppConfig
from src.infrastructure.metrics import HttpMetricsMiddleware
from src.lifespan import lifespan

from .endpoints import (
    TelegramWebhookEndpoint,
    banners_router,
    devices_router,
    health_router,
    payments_router,
    public_router,
    remnawave_router,
)
from .endpoints.device_notifications import router as device_notifications_router
from .endpoints.valutix_report import router as valutix_report_router
from .errors import install_errors
from .limits import api_quota


def resolve_cors(origins: list[str]) -> tuple[list[str], bool]:
    if "*" in origins:
        logger.warning("CORS origins set to '*'; disabling allow_credentials for safety")
        return origins, False
    return origins, True


def get_app(config: AppConfig, dispatcher: Dispatcher) -> FastAPI:
    app: FastAPI = FastAPI(
        lifespan=lifespan,
        title="Remnashop API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    cors_origins, allow_credentials = resolve_cors(list(config.origins))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    install_errors(app)
    limits = [Depends(api_quota)]
    app.include_router(health_router)
    if config.metrics_enabled:
        registry = CollectorRegistry()
        app.state.metrics_registry = registry
        app.add_middleware(HttpMetricsMiddleware, registry=registry)

        @app.get("/metrics", include_in_schema=False)
        def metrics() -> Response:
            return Response(
                generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
            )

    app.include_router(payments_router, dependencies=limits)
    app.include_router(remnawave_router)
    app.include_router(banners_router, dependencies=limits)
    if config.valutix_report_token:
        app.include_router(valutix_report_router)
    if config.tobevpn.is_enabled:
        app.include_router(devices_router, dependencies=limits)
        app.include_router(device_notifications_router, dependencies=limits)
    else:
        logger.info("ToBeVPN device endpoints are disabled: TOBEVPN_ENABLED is false")

    if config.web_enabled:
        app.include_router(public_router, dependencies=limits)

    if config.swagger_enabled:

        @app.get("/docs", include_in_schema=False)
        async def swagger_ui() -> HTMLResponse:
            return get_swagger_ui_html(
                openapi_url="/openapi.json",
                title=f"{app.title} - Swagger UI",
                swagger_ui_parameters={"persistAuthorization": True},
            )

        @app.get("/redoc", include_in_schema=False)
        async def redoc_ui() -> HTMLResponse:
            return get_redoc_html(
                openapi_url="/openapi.json",
                title=f"{app.title} - ReDoc",
            )

        @app.get("/openapi.json", include_in_schema=False)
        async def openapi_schema() -> dict:
            api_routes = [r for r in app.routes if getattr(r, "include_in_schema", True)]
            return get_openapi(title=app.title, version=app.version, routes=api_routes)

    telegram_webhook_endpoint = TelegramWebhookEndpoint(
        dispatcher=dispatcher,
        secret_token=config.bot.secret_token.get_secret_value(),
    )

    telegram_webhook_endpoint.register(app=app, path=config.bot.webhook_path)

    app.state.telegram_webhook_endpoint = telegram_webhook_endpoint
    app.state.dispatcher = dispatcher

    logger.info("FastAPI application initialized'")
    return app

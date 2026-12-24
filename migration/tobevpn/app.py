"""Private device API. Never run the old shop lifespan or its webhook setup."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from aiogram_dialog import BgManagerFactory
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.application.common import TranslatorHub
from src.application.use_cases.settings.commands.defaults import CreateDefaultSettings
from src.core.config import AppConfig
from src.infrastructure.di.providers import get_aiogram_providers
from src.telegram.dispatcher import get_bg_manager_factory, get_dispatcher
from src.web.endpoints import devices_router
from src.web.endpoints.device_notifications import router as notifications
from src.web.errors import install_errors
from src.web.limits import api_quota

from .bridge import router as bridge
from .jobs import schedule, shutdown
from .quotes import install_quotes
from .ui import router as telegram_ui

HERE = Path(__file__).parent
SEARCH = "tobevpn,public"


class DeviceDatabase(Provider):
    @provide(scope=Scope.APP, override=True)
    async def engine(self, config: AppConfig) -> AsyncIterator[AsyncEngine]:
        engine = create_async_engine(
            config.database.dsn, connect_args={"server_settings": {"search_path": SEARCH}}
        )
        try:
            yield engine
        finally:
            await engine.dispose()


async def restore_assets(conn: asyncpg.Connection, config: AppConfig) -> None:
    if await conn.fetchval("SELECT to_regclass('fork_import.assets') IS NOT NULL"):
        for name in (
            "banners/default.jpg",
            "banners/ru/earning.png",
            "translations/ru/custom.ftl",
            "translations/en/custom.ftl",
        ):
            content = await conn.fetchval(
                "SELECT content FROM fork_import.assets WHERE path=$1", name
            )
            path = config.assets_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


async def upgrade(conn: asyncpg.Connection) -> None:
    await conn.execute("SET LOCAL search_path=tobevpn,public")
    version = await conn.fetchval("SELECT version FROM tobevpn.revision")
    for step, filename in (
        (2, "orders.sql"),
        (3, "activations.sql"),
        (4, "claims.sql"),
        (5, "payments.sql"),
        (6, "platega.sql"),
        (7, "rivarapay.sql"),
        (8, "platega_checkout.sql"),
        (9, "broadcasts.sql"),
    ):
        if version < step:
            await conn.execute((HERE / filename).read_text())
            await conn.execute("UPDATE tobevpn.revision SET version=$1", step)


async def install(config: AppConfig, *, initialize: bool = False) -> None:
    db = config.database
    production = (
        os.getenv("DEVICE_SCHEMA_TARGET") == "fork_1069"
        and (db.host, db.name) == ("rs121-db", "remnashop_121")
    )
    if not production and (db.host, db.name) not in {("db", "pilot"), ("127.0.0.1", "remnashop")}:
        raise RuntimeError("Unexpected device database target")
    conn = await asyncpg.connect(db.dsn.replace("postgresql+asyncpg", "postgresql"))
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(1069, 75)")
            # From 1070 on the shop's own migrations install this schema.
            if int(await conn.fetchval("SELECT version_num FROM public.alembic_version")) < 1069:
                raise RuntimeError("Device API expects 1069 or later")
            if production and not initialize:
                if await conn.fetchval("SELECT version FROM tobevpn.revision") != 9:
                    raise RuntimeError("Run device-init before serving requests")
                return
            if await conn.fetchval("SELECT to_regclass('tobevpn.revision') IS NOT NULL"):
                if await conn.fetchval("SELECT version FROM tobevpn.revision") not in (
                    1,
                    2,
                    3,
                    4,
                    5,
                    6,
                    7,
                    8,
                    9,
                ):
                    raise RuntimeError("Unexpected device schema")
            else:
                if production and await conn.fetchval("SELECT EXISTS(SELECT FROM public.users)"):
                    raise RuntimeError("Existing users require a verified device import")
                await conn.execute("CREATE SCHEMA tobevpn; SET LOCAL search_path=tobevpn,public")
                for name in ("schema", "views"):
                    await conn.execute((HERE / f"{name}.sql").read_text())
                if await conn.fetchval("SELECT to_regclass('fork_import.source_rows') IS NOT NULL"):
                    if db.host != "127.0.0.1":
                        raise RuntimeError("Snapshot requires the ephemeral rehearsal database")
                    await conn.execute((HERE / "seed.sql").read_text())
                await conn.execute((HERE / "mutations.sql").read_text())
                await conn.execute(
                    "CREATE TABLE revision(version int PRIMARY KEY); INSERT INTO revision VALUES(1)"
                )
            await upgrade(conn)
            await conn.execute((HERE / "app_broadcasts.sql").read_text())
        # The enum value becomes usable after upgrade commits.
        async with conn.transaction():
            if await conn.fetchval("SELECT to_regclass('fork_import.gateway_flags') IS NOT NULL"):
                await conn.execute("""
                    INSERT INTO public.payment_gateways
                        (type,order_index,is_active,telegram_enabled,cabinet_enabled)
                    SELECT 'RIVARAPAY'::public.payment_gateway_type,order_index,false,false,false
                    FROM fork_import.gateway_flags WHERE type='RIVARAPAY'
                    ON CONFLICT(type) DO NOTHING
                """)
        await restore_assets(conn, config)
    finally:
        await conn.close()


def create_app() -> FastAPI:
    config = AppConfig.get()
    dispatcher = get_dispatcher(config)
    container = make_async_container(
        *get_aiogram_providers(),
        DeviceDatabase(),
        context={AppConfig: config, BgManagerFactory: get_bg_manager_factory(dispatcher)},
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            await install(config)
            logger.disable("src.telegram.routers.menu.getters")
            await container.get(TranslatorHub)
            async with container() as scope:
                await (await scope.get(CreateDefaultSettings)).system()
            task = asyncio.create_task(schedule(container))
            try:
                yield
            finally:
                await shutdown(task)
        finally:
            await container.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    install_errors(app)

    @app.exception_handler(TimeoutError)
    async def timeout(request: Request, error: TimeoutError) -> JSONResponse:
        if request.url.path != "/api/user/promocodes/activate":
            raise error
        return JSONResponse(
            status_code=503,
            content={
                "code": "PROMOCODE_TIMEOUT",
                "detail": "Activation not confirmed. Retry with the same request_id.",
            },
        )

    install_quotes()
    app.include_router(bridge)
    app.include_router(telegram_ui)
    setup_dishka(container, app)
    if not config.tobevpn.is_enabled:
        raise RuntimeError("Expected TOBEVPN_ENABLED")
    for router in (devices_router, notifications):
        app.include_router(router, dependencies=[Depends(api_quota)])

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ready": True}

    return app

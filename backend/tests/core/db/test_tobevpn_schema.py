import uuid
from typing import AsyncIterator, Final

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import AppConfig
from app.core.constants import ALEMBIC_INI
from app.core.db.fork_revision import restamp_fork_revision

_BEFORE: Final[str] = "1069"
_USER: Final[str] = (
    "INSERT INTO public.users (telegram_id, name, role, language, referral_code, is_blocked) "
    "VALUES (1, 'Customer', 'USER', 'RU', 'code', false)"
)

# every column, view, function, trigger, constraint, index and enum value of the schema
_OBJECTS: Final[str] = """
    SELECT string_agg(line, chr(10) ORDER BY line) FROM (
        SELECT format('%s.%s %s %s %s', c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
                      a.attnotnull, pg_get_expr(d.adbin, d.adrelid)) AS line
          FROM pg_class c
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
          LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
         WHERE c.relnamespace = 'tobevpn'::regnamespace AND c.relkind IN ('r', 'v')
        UNION ALL
        SELECT relname || pg_get_viewdef(oid) FROM pg_class
         WHERE relnamespace = 'tobevpn'::regnamespace AND relkind = 'v'
        UNION ALL
        SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace = 'tobevpn'::regnamespace
        UNION ALL
        SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_proc f ON f.oid = t.tgfoid
         WHERE NOT t.tgisinternal AND f.pronamespace = 'tobevpn'::regnamespace
        UNION ALL
        SELECT conrelid::regclass || pg_get_constraintdef(oid) FROM pg_constraint
         WHERE connamespace = 'tobevpn'::regnamespace
        UNION ALL
        SELECT indexdef FROM pg_indexes WHERE schemaname = 'tobevpn'
        UNION ALL
        SELECT t.typname || e.enumsortorder || e.enumlabel
          FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
         WHERE t.typnamespace = 'tobevpn'::regnamespace
    ) AS objects
"""


def _alembic(connection: Connection, operation: str, revision: str) -> None:
    config = Config(str(ALEMBIC_INI))
    config.attributes["connection"] = connection
    getattr(command, operation)(config, revision)


async def _migrate(engine: AsyncEngine, operation: str, revision: str) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(_alembic, operation, revision)


async def _version(engine: AsyncEngine) -> str:
    async with engine.connect() as connection:
        return str(await connection.scalar(text("SELECT version_num FROM alembic_version")))


async def _execute(engine: AsyncEngine, *statements: str) -> None:
    async with engine.begin() as connection:
        for statement in statements:
            await connection.execute(text(statement))


@pytest.fixture
async def shop(config: AppConfig) -> AsyncIterator[AsyncEngine]:
    """A database of its own at the revision before the schema came with the migrations."""
    name = f"remnashop_schema_{uuid.uuid4().hex[:8]}"
    admin = create_async_engine(config.database.dsn, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_async_engine(config.database.model_copy(update={"name": name}).dsn)
    try:
        await _migrate(engine, "upgrade", _BEFORE)
        yield engine
    finally:
        await engine.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        await admin.dispose()


async def test_an_empty_shop_gets_the_schema_and_its_settings(shop: AsyncEngine) -> None:
    async with shop.begin() as connection:
        await connection.run_sync(_alembic, "upgrade", "head")
        # later revisions of the same transaction must not land in `tobevpn`
        assert await connection.scalar(text("SELECT current_schema()")) == "public"

    async with shop.connect() as connection:
        assert await connection.scalar(text("SELECT earning FROM tobevpn.settings")) == {}
        assert await connection.scalar(text("SELECT count(*) FROM tobevpn.transactions")) == 0


async def test_the_installed_schema_is_kept_with_its_data(shop: AsyncEngine) -> None:
    await _migrate(shop, "upgrade", "head")
    await _execute(
        shop,
        _USER,
        "INSERT INTO tobevpn.profile (user_id, billing_email) SELECT id, 'a@b.c' FROM public.users",
        """UPDATE tobevpn.settings SET earning = '{"enabled": true}'""",
    )
    # what the previous release leaves behind
    await _migrate(shop, "downgrade", _BEFORE)
    assert await _version(shop) == _BEFORE

    await _migrate(shop, "upgrade", "head")

    async with shop.connect() as connection:
        assert await connection.scalar(text("SELECT billing_email FROM tobevpn.profile")) == "a@b.c"
        stored = await connection.scalar(text("SELECT earning FROM tobevpn.settings"))
        assert stored == {"enabled": True}
    head = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_current_head()
    assert await _version(shop) == head


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("UPDATE tobevpn.revision SET version = 8", "has version 8, expected 9"),
        ("DROP TABLE tobevpn.revision", "has version None"),
        ("DROP VIEW tobevpn.transactions", "missing: transactions"),
        (
            "DROP TRIGGER platega_excludes_yookassa ON public.recurring_payments",
            "missing: platega_excludes_yookassa",
        ),
    ],
)
async def test_an_unfinished_schema_stops_the_upgrade(
    shop: AsyncEngine, damage: str, message: str
) -> None:
    await _migrate(shop, "upgrade", "head")
    await _migrate(shop, "downgrade", _BEFORE)
    await _execute(shop, damage)

    with pytest.raises(RuntimeError, match=message):
        await _migrate(shop, "upgrade", "head")

    assert await _version(shop) == _BEFORE


async def test_the_number_of_the_first_release_becomes_the_forks_own(shop: AsyncEngine) -> None:
    await _migrate(shop, "upgrade", "9001")
    await _execute(shop, "UPDATE alembic_version SET version_num = '1070'")

    await _migrate(shop, "upgrade", "head")

    head = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_current_head()
    assert await _version(shop) == head


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE announcements ADD COLUMN pushed_at timestamptz",
        "DROP SCHEMA tobevpn CASCADE",
    ],
)
async def test_the_same_number_of_upstream_is_left_alone(shop: AsyncEngine, statement: str) -> None:
    await _migrate(shop, "upgrade", "9001")
    await _execute(shop, "UPDATE alembic_version SET version_num = '1070'", statement)

    async with shop.begin() as connection:
        await connection.run_sync(restamp_fork_revision)

    assert await _version(shop) == "1070"


async def test_customers_without_the_schema_stop_the_upgrade(shop: AsyncEngine) -> None:
    await _execute(shop, _USER)

    with pytest.raises(RuntimeError, match="no 'tobevpn' schema"):
        await _migrate(shop, "upgrade", "head")

    assert await _version(shop) == _BEFORE


async def _objects(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as connection:
        return str(await connection.scalar(text(_OBJECTS))).splitlines()


async def test_the_way_back_restores_what_the_device_service_had(shop: AsyncEngine) -> None:
    await _migrate(shop, "upgrade", "9001")
    before = await _objects(shop)

    await _migrate(shop, "upgrade", "9002")
    assert len(await _objects(shop)) < len(before)
    await _migrate(shop, "downgrade", "9001")

    assert await _objects(shop) == before
    async with shop.connect() as connection:
        assert await connection.scalar(text("SELECT version FROM tobevpn.revision")) == 9
        assert await connection.scalar(text("SELECT current_schema()")) == "public"


async def test_the_settings_of_the_tasks_outlive_the_cleanup(shop: AsyncEngine) -> None:
    await _migrate(shop, "upgrade", "9001")
    await _execute(
        shop,
        """UPDATE tobevpn.settings SET earning = '{"enabled": true}', access = '{"mode": "x"}'""",
    )

    for operation, revision in (("upgrade", "9002"), ("downgrade", "9001"), ("upgrade", "9002")):
        await _migrate(shop, operation, revision)
        async with shop.connect() as connection:
            stored = await connection.scalar(text("SELECT earning FROM tobevpn.settings"))
        assert stored == {"enabled": True}


async def test_no_view_holds_the_columns_upstream_drops(shop: AsyncEngine) -> None:
    await _migrate(shop, "upgrade", "9002")

    await _execute(
        shop,
        "ALTER TABLE public.subscriptions DROP COLUMN expiry_disabled_at",
        "ALTER TABLE public.subscriptions DROP COLUMN paused_by_channel_leave",
        "SELECT * FROM tobevpn.subscriptions",
    )

from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.cli.legacy.errors import LegacyMigrationError
from app.cli.legacy.schema import recorded_origin


async def _require_legacy(connection: AsyncConnection) -> None:
    found = await connection.scalar(
        text("SELECT 1 FROM information_schema.schemata WHERE schema_name = 'legacy'")
    )
    if found is None:
        raise LegacyMigrationError("Schema 'legacy' does not exist: nothing to roll back")


async def rollback(engine: AsyncEngine) -> Optional[str]:
    """Returns the revision the old image ran on, if the migration recorded it."""
    async with engine.begin() as connection:
        await _require_legacy(connection)
        original = await recorded_origin(connection, "legacy")
        # the new schema's pg_trgm would go with it, and with it any old index on it
        if await connection.scalar(
            text(
                "SELECT 1 FROM pg_extension "
                "WHERE extname = 'pg_trgm' AND extnamespace = 'public'::regnamespace"
            )
        ):
            await connection.execute(text("ALTER EXTENSION pg_trgm SET SCHEMA legacy"))
        await connection.execute(text("DROP SCHEMA public CASCADE"))
        # its tables would outlive the rows of `public` they point at
        await connection.execute(text("DROP SCHEMA IF EXISTS tobevpn CASCADE"))
        await connection.execute(text("ALTER SCHEMA legacy RENAME TO public"))
    return original


async def drop_legacy(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await _require_legacy(connection)
        await connection.execute(text("DROP SCHEMA legacy CASCADE"))

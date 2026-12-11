import asyncio
import os
from contextlib import suppress

from src.core.config.database import DatabaseConfig


async def run_postgres(
    program: str,
    database: DatabaseConfig,
    *args: str,
    database_name: str | None = None,
) -> None:
    process = await asyncio.create_subprocess_exec(
        program,
        "--no-password",
        "--host",
        database.host,
        "--port",
        str(database.port),
        "--username",
        database.user,
        "--dbname",
        database_name if database_name is not None else database.name,
        *args,
        env={**os.environ, "PGPASSWORD": database.password.get_secret_value()},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(f"{program} failed: {stderr.decode(errors='replace').strip()}")

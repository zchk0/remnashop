from dishka.integrations.taskiq import FromDishka, inject
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.application.use_cases.backup.commands import AutoBackupDatabase
from src.infrastructure.taskiq.broker import broker


@broker.task(schedule=[{"cron": "0 * * * *"}])
@inject(patch_module=True)
async def auto_backup_task(
    auto_backup: FromDishka[AutoBackupDatabase], engine: FromDishka[AsyncEngine]
) -> None:
    # A redelivered tick must not race the worker writing or rotating the files.
    # The transaction-scoped lock is released even when that worker disconnects.
    async with engine.connect() as connection, connection.begin():
        await connection.execute(text("SET LOCAL idle_in_transaction_session_timeout = 0"))
        acquired = await connection.scalar(text("SELECT pg_try_advisory_xact_lock(1745702456, 1)"))
        if acquired:
            await auto_backup.system()

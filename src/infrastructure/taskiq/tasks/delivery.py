from dishka.integrations.taskiq import FromDishka, inject

from src.application.common.uow import UnitOfWork
from src.infrastructure.database.dao.outbox import PostgresOutbox
from src.infrastructure.services.delivery import DeliveryWorker
from src.infrastructure.taskiq.broker import broker


@broker.task(schedule=[{"cron": "* * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def sweep_deliveries(worker: FromDishka[DeliveryWorker]) -> None:
    await worker.sweep()


@broker.task(schedule=[{"cron": "17 * * * *"}], retry_on_error=False)
@inject(patch_module=True)
async def prune_deliveries(outbox: FromDishka[PostgresOutbox], uow: FromDishka[UnitOfWork]) -> None:
    async with uow:
        await outbox.prune()
        await uow.commit()

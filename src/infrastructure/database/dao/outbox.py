import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID

from loguru import logger
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.delivery import Delivery
from src.application.dto import TransactionDto
from src.core.enums import TransactionStatus
from src.core.utils.time import datetime_now
from src.infrastructure.database.models import EventLog, Transaction
from src.infrastructure.database.models import OutboxEntry as Entry

MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=10)


class PostgresOutbox:
    """All changes use the caller's session. The caller owns commit and rollback."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _log(self, row: Entry, reason: str | None = None) -> None:
        self.session.add(
            EventLog(
                kind=row.kind,
                source_id=row.source_id,
                user_id=row.user_id,
                status=row.status,
                attempt=row.attempts,
                reason=reason,
                created_at=datetime_now(),
            )
        )

    async def stage(
        self, kind: str, source_id: UUID, user_id: int, payload: dict[str, Any] | None = None
    ) -> None:
        now = datetime_now()
        row = await self.session.scalar(
            insert(Entry)
            .values(
                kind=kind,
                source_id=source_id,
                user_id=user_id,
                payload=payload or {},
                status="pending",
                attempts=0,
                created_at=now,
                updated_at=now,
                due_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_event_outbox_source")
            .returning(Entry)
        )
        if row:
            self._log(row)

    async def due(self, limit: int = 100) -> list[tuple[str, UUID]]:
        rows = await self.session.execute(
            select(Entry.kind, Entry.source_id)
            .where(Entry.status.in_(("pending", "running")), Entry.due_at <= datetime_now())
            .order_by(Entry.due_at, Entry.id)
            .limit(limit)
        )
        return list(rows.tuples())

    async def claim(self, kind: str, source_id: UUID) -> Delivery | None:
        now = datetime_now()
        row = await self.session.scalar(
            select(Entry)
            .where(
                Entry.kind == kind,
                Entry.source_id == source_id,
                Entry.due_at <= now,
                Entry.status.in_(("pending", "running")),
            )
            .execution_options(populate_existing=True)
            .with_for_update(skip_locked=True)
        )
        if not row:
            return None
        row.updated_at = now
        if row.status == "running" and kind == "issue":
            # Never repeat a non-idempotent panel write after losing its response.
            row.status = "review"
            self._log(row, "uncertain_panel_result")
            return None
        if row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
            self._log(row, "lease_expired")
            return None
        if kind == "issue":
            order = await self.session.scalar(
                select(Transaction)
                .where(Transaction.payment_id == source_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            if (
                not order
                or order.user_id != row.user_id
                or order.status != TransactionStatus.COMPLETED
                or order.fulfilled_at
                or order.is_test
            ):
                row.status = "skipped"
                self._log(row, "order_not_eligible")
                return None
        row.attempts += 1
        row.status = "running"
        row.due_at = now + LEASE
        self._log(row)
        await self.session.flush()
        return Delivery(kind, source_id, row.user_id, row.attempts, row.created_at, row.payload)

    async def finish(self, job: Delivery, status: str, reason: str | None = None) -> None:
        now = datetime_now()
        if status == "pending" and job.attempt >= MAX_ATTEMPTS:
            status = "failed"
        due = now + timedelta(minutes=2 ** (job.attempt - 1)) if status == "pending" else now
        row = await self.session.scalar(
            update(Entry)
            .where(
                Entry.kind == job.kind,
                Entry.source_id == job.source_id,
                Entry.status == "running",
                Entry.attempts == job.attempt,
            )
            .values(status=status, updated_at=now, due_at=due)
            .returning(Entry)
            .execution_options(populate_existing=True)
        )
        if not row:
            raise RuntimeError("Delivery lease no longer owned")
        self._log(row, reason)

    async def issued(self, job: Delivery, order: TransactionDto, previous: dict[str, Any]) -> None:
        if job.kind != "issue" or job.source_id != order.payment_id or job.user_id != order.user_id:
            raise ValueError("Wrong issue job")
        saved = await self.session.scalar(
            update(Transaction)
            .where(
                Transaction.payment_id == order.payment_id,
                Transaction.status == TransactionStatus.COMPLETED,
                Transaction.fulfilled_at.is_(None),
            )
            .values(
                fulfilled_at=datetime_now(),
                term_started_at=order.term_started_at,
                issued_subscription_id=order.issued_subscription_id,
                added_days=order.added_days,
            )
            .returning(Transaction.id)
        )
        if not saved:
            raise RuntimeError("Payment changed while issuing subscription")
        await self.finish(job, "done")
        if order.issued_by is None:
            await self.stage("purchase", order.payment_id, order.user_id, previous)
            if not order.pricing.is_free:
                await self.stage("rewards", order.payment_id, order.user_id)

    async def prune(self) -> None:
        now = datetime_now()
        await self.session.execute(
            delete(Entry).where(
                Entry.id.in_(
                    select(Entry.id)
                    .where(
                        Entry.status.in_(("done", "skipped")),
                        Entry.updated_at < now - timedelta(days=30),
                    )
                    .limit(2000)
                )
            )
        )
        await self.session.execute(
            delete(EventLog).where(
                EventLog.id.in_(
                    select(EventLog.id)
                    .where(EventLog.created_at < now - timedelta(days=90))
                    .limit(5000)
                )
            )
        )

    async def wake(self) -> None:
        # A scheduler sweep is authoritative. Redis only shortens the normal latency.
        try:
            from src.infrastructure.taskiq.tasks.delivery import sweep_deliveries  # noqa: PLC0415

            async with asyncio.timeout(3):
                await sweep_deliveries.kiq()  # type: ignore[call-overload]
        except Exception:
            logger.warning("Outbox dispatch deferred to the next sweep")

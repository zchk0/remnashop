from datetime import datetime
from typing import Any, Final, Optional

from sqlalchemy import RowMapping, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.singleton import SINGLETON_ID
from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError
from app.modules.tasker.dto import (
    ChannelTaskDto,
    CreateChannelTaskDto,
    TaskerSettingsDto,
    TaskerSummaryDto,
)

_TASKS: Final[str] = """
    SELECT t.id, t.title, t.channel_id, t.channel_url, t.days, t.reset_traffic, t.discount,
           t.max_claims, t.active AS is_active, t.plan_id, t.trial_plan_id, t.trial_days,
           t.created_at, c.claims_count, c.completed_count
      FROM tobevpn.channel_tasks AS t
      CROSS JOIN LATERAL (
           SELECT count(*) AS claims_count,
                  count(*) FILTER (WHERE status = 'completed') AS completed_count
             FROM tobevpn.channel_claims WHERE task_id = t.id) AS c
     WHERE NOT t.deleted
"""


def _not_found(task_id: int) -> NotFoundError:
    return NotFoundError(f"Task '{task_id}' not found", code=ErrorCode.CHANNEL_TASK_NOT_FOUND)


class ChannelTaskRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_all(self) -> list[ChannelTaskDto]:
        result = await self._session.execute(text(f"{_TASKS} ORDER BY t.id"))
        return [self._to_dto(row) for row in result.mappings()]

    async def get_by_id(self, task_id: int) -> ChannelTaskDto:
        result = await self._session.execute(text(f"{_TASKS} AND t.id = :id"), {"id": task_id})
        row = result.mappings().one_or_none()
        if row is None:
            raise _not_found(task_id)
        return self._to_dto(row)

    async def get_by_id_for_update(self, task_id: int) -> ChannelTaskDto:
        # locked by a statement of its own: the counts below must see what the
        # transaction it waited for has reserved
        await self._session.execute(
            text("SELECT id FROM tobevpn.channel_tasks WHERE id = :id FOR UPDATE"), {"id": task_id}
        )
        return await self.get_by_id(task_id)

    async def create(self, data: CreateChannelTaskDto) -> ChannelTaskDto:
        task_id = await self._session.scalar(
            text("""
                INSERT INTO tobevpn.channel_tasks
                    (title, channel_id, channel_url, days, reset_traffic, discount, max_claims,
                     active, deleted, plan_id, trial_plan_id, trial_days)
                VALUES (:title, :channel_id, :channel_url, :days, :reset_traffic, :discount,
                        :max_claims, :is_active, false, :plan_id, :trial_plan_id, :trial_days)
                RETURNING id
            """),
            vars(data),
        )
        assert task_id is not None
        return await self.get_by_id(task_id)

    async def save(self, task: ChannelTaskDto) -> ChannelTaskDto:
        await self._session.execute(
            text("""
                UPDATE tobevpn.channel_tasks
                   SET title = :title, channel_id = :channel_id, channel_url = :channel_url,
                       days = :days, reset_traffic = :reset_traffic, discount = :discount,
                       max_claims = :max_claims, active = :is_active, plan_id = :plan_id,
                       trial_plan_id = :trial_plan_id, trial_days = :trial_days, updated_at = now()
                 WHERE id = :id
            """),
            task.model_dump(exclude={"created_at", "claims_count", "completed_count"}),
        )
        return await self.get_by_id(task.id)

    async def mark_deleted(self, task_id: int) -> None:
        # the row stays: its claims are the history and the ban on a second reward
        await self._session.execute(
            text("""
                UPDATE tobevpn.channel_tasks
                   SET deleted = true, active = false, updated_at = now() WHERE id = :id
            """),
            {"id": task_id},
        )

    async def get_summary(
        self,
        *,
        day_start: datetime,
        week_start: datetime,
        month_start: datetime,
        hide_staff_from: Optional[int],
    ) -> TaskerSummaryDto:
        result = await self._session.execute(
            text(f"""
                WITH tasks AS ({_TASKS}), done AS (
                    SELECT completed_at FROM tobevpn.channel_claims WHERE status = 'completed')
                SELECT (SELECT count(*) FROM done WHERE completed_at >= :day) AS completed_today,
                       (SELECT count(*) FROM done WHERE completed_at >= :week) AS completed_week,
                       (SELECT count(*) FROM done WHERE completed_at >= :month) AS completed_month,
                       (SELECT count(*) FROM done) AS completed_total,
                       (SELECT count(*) FROM tobevpn.channel_claims AS c
                          JOIN public.users AS u ON u.id = c.user_id
                         WHERE c.status <> 'completed'
                           AND (CAST(:viewer AS int) IS NULL OR u.role::text = 'USER'
                                OR u.id = :viewer)) AS pending_claims,
                       (SELECT count(*) FROM tasks WHERE is_active
                           AND (max_claims IS NULL OR claims_count < max_claims)) AS active_tasks,
                       (SELECT count(*) FROM tasks WHERE claims_count >= max_claims) AS full_tasks
            """),
            {"day": day_start, "week": week_start, "month": month_start, "viewer": hide_staff_from},
        )
        return TaskerSummaryDto.model_validate(dict(result.mappings().one()))

    async def find_current_subscription_id(self, user_id: int) -> Optional[int]:
        """The one rewards go to: the chosen one, else the newest active, else the newest."""
        found: Optional[int] = await self._session.scalar(
            text("""
                SELECT s.id FROM public.subscriptions AS s
                  LEFT JOIN tobevpn.profile AS p ON p.user_id = s.user_id
                 WHERE s.user_id = :user_id AND s.status <> 'DELETED'
                 ORDER BY (s.id = p.current_subscription_id) DESC NULLS LAST,
                          (s.status = 'ACTIVE') DESC, s.created_at DESC, s.id DESC
                 LIMIT 1
            """),
            {"user_id": user_id},
        )
        return found

    def _to_dto(self, row: RowMapping) -> ChannelTaskDto:
        return ChannelTaskDto.model_validate(dict(row))


class TaskerSettingsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self) -> TaskerSettingsDto:
        return self._to_dto(await self._read(for_update=False) or {})

    async def get_for_update(self) -> TaskerSettingsDto:
        stored = await self._read(for_update=True)
        if stored is None:
            raise NotFoundError(
                "The ToBeVPN settings row is missing", code=ErrorCode.TASKER_SETTINGS_MISSING
            )
        return self._to_dto(stored)

    async def save(self, settings: TaskerSettingsDto) -> None:
        # merged: the stored object holds keys only the old service reads
        await self._session.execute(
            text("""
                UPDATE tobevpn.settings SET earning = earning || :settings, updated_at = now()
                 WHERE id = :id
            """).bindparams(bindparam("settings", type_=JSONB)),
            {"id": SINGLETON_ID, "settings": settings.model_dump(mode="json")},
        )

    async def _read(self, *, for_update: bool) -> Optional[dict[str, Any]]:
        lock = "FOR UPDATE" if for_update else ""
        stored: Optional[dict[str, Any]] = await self._session.scalar(
            text(f"SELECT earning FROM tobevpn.settings WHERE id = :id {lock}").columns(
                earning=JSONB
            ),
            {"id": SINGLETON_ID},
        )
        return stored

    def _to_dto(self, stored: dict[str, Any]) -> TaskerSettingsDto:
        return TaskerSettingsDto.model_validate(stored)

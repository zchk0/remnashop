from datetime import timedelta
from typing import Final, Optional, cast

from sqlalchemy import CursorResult, RowMapping, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.error_codes import ErrorCode
from app.core.exceptions import NotFoundError
from app.modules.tasker.dto import (
    CreateTaskClaimDto,
    ListTaskClaimsDto,
    TaskClaimDto,
    TaskClaimItemDto,
)

_COLUMNS: Final[str] = """
    id, task_id, user_id, status, coalesce(payload -> 'task_snapshot', '{}') AS task,
    payload -> 'reward' AS reward, coalesce(payload -> 'before', '{}') AS before,
    subscription_applied, reset_applied, created_at, completed_at,
    (payload #>> '{run,subscription_id}')::int AS applied_subscription_id,
    coalesce((payload #>> '{run,attempt_count}')::int, 0) AS attempt_count,
    (payload #>> '{run,next_attempt_at}')::timestamptz AS next_attempt_at,
    payload #>> '{run,last_error}' AS last_error
"""
_JSON_COLUMNS: Final[dict[str, type[JSONB]]] = {"task": JSONB, "reward": JSONB, "before": JSONB}
# the old service's reservations hold another payload: an admin closes them by hand
_OWN_RESERVATION: Final[str] = "status = 'pending' AND payload ? 'reward'"
_LEASED: Final[str] = """
    payload = jsonb_set(payload, '{run}', payload -> 'run' || jsonb_build_object(
        'attempt_count', (payload #>> '{run,attempt_count}')::int + 1, 'last_error', NULL,
        'next_attempt_at', statement_timestamp() + CAST(:lease AS interval))),
    updated_at = now()
"""


class TaskClaimRepository:
    """A row reserves the customer's place and reward before anything is given."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_by_user(self, user_id: int) -> list[TaskClaimDto]:
        result = await self._session.execute(
            text(f"""
                SELECT {_COLUMNS} FROM tobevpn.channel_claims WHERE user_id = :user_id ORDER BY id
            """).columns(**_JSON_COLUMNS),
            {"user_id": user_id},
        )
        return [self._to_dto(row) for row in result.mappings()]

    async def get_by_id_for_update(self, claim_id: int) -> TaskClaimDto:
        claim = await self._one(
            f"SELECT {_COLUMNS} FROM tobevpn.channel_claims WHERE id = :id FOR UPDATE",
            {"id": claim_id},
        )
        if claim is None:
            raise NotFoundError(
                f"Task claim '{claim_id}' not found", code=ErrorCode.CHANNEL_TASK_CLAIM_NOT_FOUND
            )
        return claim

    async def create(self, data: CreateTaskClaimDto, *, lease: timedelta) -> TaskClaimDto:
        result = await self._session.execute(
            text(f"""
                INSERT INTO tobevpn.channel_claims
                    (task_id, user_id, status, subscription_applied, reset_started,
                     reset_applied, payload)
                VALUES (:task_id, :user_id, 'pending', false, false, false,
                        CAST(:payload AS jsonb) || jsonb_build_object('run', jsonb_build_object(
                            'attempt_count', 1, 'last_error', NULL,
                            'next_attempt_at',
                            statement_timestamp() + CAST(:lease AS interval))))
                RETURNING {_COLUMNS}
            """)
            .bindparams(bindparam("payload", type_=JSONB))
            .columns(**_JSON_COLUMNS),
            {
                "task_id": data.task.id,
                "user_id": data.user_id,
                "lease": lease,
                "payload": {
                    "task_snapshot": self._task_snapshot(data),
                    "reward": data.reward.model_dump(mode="json"),
                    "before": data.before.model_dump(mode="json"),
                },
            },
        )
        return self._to_dto(result.mappings().one())

    async def lease(self, claim_id: int, *, lease: timedelta) -> Optional[TaskClaimDto]:
        """For someone asking again: an attempt that failed needn't wait for its turn, one
        still running isn't disturbed."""
        return await self._one(
            f"""
            UPDATE tobevpn.channel_claims SET {_LEASED}
             WHERE id = :id AND {_OWN_RESERVATION}
               AND (payload #>> '{{run,last_error}}' IS NOT NULL
                    OR (payload #>> '{{run,next_attempt_at}}')::timestamptz
                        <= statement_timestamp())
            RETURNING {_COLUMNS}
            """,
            {"id": claim_id, "lease": lease},
        )

    async def lease_due(self, *, lease: timedelta) -> Optional[TaskClaimDto]:
        return await self._one(
            f"""
            UPDATE tobevpn.channel_claims SET {_LEASED}
             WHERE id = (SELECT id FROM tobevpn.channel_claims
                          WHERE {_OWN_RESERVATION}
                            AND (payload #>> '{{run,next_attempt_at}}')::timestamptz
                                <= statement_timestamp()
                          ORDER BY (payload #>> '{{run,next_attempt_at}}')::timestamptz, id
                          LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING {_COLUMNS}
            """,
            {"lease": lease},
        )

    async def mark_subscription_applied(self, claim_id: int, subscription_id: int) -> None:
        await self._changed(
            """
            UPDATE tobevpn.channel_claims
               SET subscription_applied = true, updated_at = now(),
                   payload = jsonb_set(payload, '{run,subscription_id}',
                                       to_jsonb(CAST(:subscription_id AS int)))
             WHERE id = :id
            """,
            {"id": claim_id, "subscription_id": subscription_id},
        )

    async def mark_reset_applied(self, claim_id: int) -> None:
        await self._changed(
            """
            UPDATE tobevpn.channel_claims
               SET reset_started = true, reset_applied = true, updated_at = now() WHERE id = :id
            """,
            {"id": claim_id},
        )

    async def complete(self, claim_id: int) -> bool:
        return await self._changed(
            """
            UPDATE tobevpn.channel_claims
               SET status = 'completed', completed_at = now(), updated_at = now(),
                   payload = payload #- '{run,next_attempt_at}' #- '{run,last_error}'
             WHERE id = :id AND status = 'pending'
            """,
            {"id": claim_id},
        )

    async def schedule_retry(self, claim_id: int, error: str, delay: Optional[timedelta]) -> None:
        """Without a delay the reservation waits for a person."""
        await self._changed(
            f"""
            UPDATE tobevpn.channel_claims
               SET updated_at = now(),
                   payload = jsonb_set(payload, '{{run}}',
                       payload -> 'run' || jsonb_build_object(
                           'last_error', CAST(:error AS text),
                           'next_attempt_at', statement_timestamp() + CAST(:delay AS interval)))
             WHERE id = :id AND {_OWN_RESERVATION}
            """,
            {"id": claim_id, "error": error, "delay": delay},
        )

    async def release(self, claim_id: int) -> None:
        await self._changed(
            f"DELETE FROM tobevpn.channel_claims WHERE id = :id AND {_OWN_RESERVATION}",
            {"id": claim_id},
        )

    async def delete_completed(self, task_id: int) -> None:
        # a pending one may have given a part of its reward already
        await self._changed(
            "DELETE FROM tobevpn.channel_claims WHERE task_id = :id AND status = 'completed'",
            {"id": task_id},
        )

    async def list_paginated(
        self, data: ListTaskClaimsDto, *, hide_staff_from: Optional[int]
    ) -> tuple[list[TaskClaimItemDto], int]:
        source = """
              FROM tobevpn.channel_claims AS c
              JOIN tobevpn.channel_tasks AS t ON t.id = c.task_id
              JOIN public.users AS u ON u.id = c.user_id
             WHERE (CAST(:task_id AS int) IS NULL OR c.task_id = :task_id)
               AND (CAST(:status AS text) IS NULL OR c.status = :status)
               AND (CAST(:viewer AS int) IS NULL OR u.role::text = 'USER' OR u.id = :viewer)
        """
        values = {
            "task_id": data.task_id,
            "status": data.status.value if data.status is not None else None,
            "viewer": hide_staff_from,
        }
        total = await self._session.scalar(text(f"SELECT count(*) {source}"), values)
        # the old service kept the reward at the top level of the payload
        result = await self._session.execute(
            text(f"""
                SELECT c.id, c.task_id, c.user_id, u.name AS user_name, c.status, c.created_at,
                       c.completed_at,
                       coalesce(c.payload #>> '{{task_snapshot,title}}', t.title) AS task_title,
                       coalesce((c.payload #>> '{{reward,days}}')::int,
                                (c.payload ->> 'days')::int, 0) AS days,
                       coalesce((c.payload #>> '{{reward,discount}}')::int,
                                (c.payload ->> 'discount')::int, 0) AS discount,
                       coalesce((c.payload #>> '{{reward,reset_traffic}}')::bool,
                                (c.payload ->> 'reset_traffic')::bool, false) AS reset_traffic,
                       (c.payload #>> '{{run,next_attempt_at}}')::timestamptz AS next_attempt_at,
                       c.payload #>> '{{run,last_error}}' AS last_error
                {source}
                 ORDER BY (c.status = 'pending') DESC, c.created_at DESC, c.id DESC
                 LIMIT :limit OFFSET :offset
            """),
            {**values, "limit": data.page_size, "offset": (data.page - 1) * data.page_size},
        )
        return [self._to_item_dto(row) for row in result.mappings()], total or 0

    async def _one(self, statement: str, values: dict[str, object]) -> Optional[TaskClaimDto]:
        result = await self._session.execute(text(statement).columns(**_JSON_COLUMNS), values)
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def _changed(self, statement: str, values: dict[str, object]) -> bool:
        result = await self._session.execute(text(statement), values)
        return cast(CursorResult, result).rowcount > 0

    def _task_snapshot(self, data: CreateTaskClaimDto) -> dict[str, object]:
        # the old service rebuilds its task from these names while it still draws the menu
        task = data.task.model_dump(mode="json", exclude={"is_active", "created_at"})
        task["completed_claims_count"] = task.pop("completed_count")
        return task | {"active": data.task.is_active, "deleted": False}

    def _to_dto(self, row: RowMapping) -> TaskClaimDto:
        return TaskClaimDto.model_validate(dict(row))

    def _to_item_dto(self, row: RowMapping) -> TaskClaimItemDto:
        return TaskClaimItemDto.model_validate(dict(row))

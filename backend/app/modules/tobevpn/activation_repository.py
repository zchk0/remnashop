from datetime import timedelta
from typing import Final, Optional, cast
from uuid import UUID

from sqlalchemy import CursorResult, RowMapping, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import PromocodeRewardType
from app.modules.tobevpn.dto import (
    CreateDeviceActivationDto,
    DeviceActivationDto,
    PromocodeFlagsDto,
)

_COLUMNS: Final[str] = """
    id, COALESCE(promocode_id, deleted_promocode_id) AS promocode_id,
    user_id, request_id, code_snapshot AS code,
    reward_type_snapshot::text AS reward_type, reward_snapshot AS reward, plan_snapshot,
    reset_traffic, status, remote_action, target_subscription_id, attempt_count, next_retry_at
"""
# a reservation of this service; the old one retries PENDING rows only and never dates a
# review, so the two can't take each other's rows
_OWN_RESERVATION: Final[str] = "status = 'REQUIRES_REVIEW' AND next_retry_at IS NOT NULL"


class PromocodeActivationRepository:
    """Activations by the apps: a row reserves the code before its reward is given."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_request(self, request_id: UUID) -> None:
        # the old service derives the same key, so the two never reserve one request twice
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": request_id.int & ((1 << 63) - 1)}
        )

    async def find(self, request_id: UUID) -> Optional[DeviceActivationDto]:
        result = await self._session.execute(
            text(f"""
                SELECT {_COLUMNS} FROM tobevpn.promocode_activations
                 WHERE request_id = :request_id
            """),
            {"request_id": request_id},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def find_flags(self, promocode_id: int) -> PromocodeFlagsDto:
        result = await self._session.execute(
            text("""
                SELECT reset_traffic, yearly_reward_key IS NOT NULL AS is_yearly
                  FROM tobevpn.promo_flags WHERE promocode_id = :id
            """),
            {"id": promocode_id},
        )
        row = result.mappings().one_or_none()
        if row is None:
            return PromocodeFlagsDto(reset_traffic=False, is_yearly=False)
        return PromocodeFlagsDto(reset_traffic=row["reset_traffic"], is_yearly=row["is_yearly"])

    async def has_unresolved(self, user_id: int) -> bool:
        found = await self._session.scalar(
            text("""
                SELECT EXISTS (SELECT FROM tobevpn.promocode_activations
                                WHERE user_id = :user_id AND status <> 'APPLIED')
            """),
            {"user_id": user_id},
        )
        return bool(found)

    async def create(
        self, data: CreateDeviceActivationDto, *, lease: Optional[timedelta]
    ) -> DeviceActivationDto:
        """A reservation held for `lease`; without one the reward is in already."""
        result = await self._session.execute(
            text(f"""
                INSERT INTO tobevpn.promocode_activations
                    (promocode_id, user_id, request_id, activated_at, code_snapshot,
                     reward_type_snapshot, reward_snapshot, plan_snapshot, reset_traffic,
                     target_subscription_id, status, remote_action, attempt_count, next_retry_at)
                VALUES (:promocode_id, :user_id, :request_id, statement_timestamp(), :code,
                        CAST(:reward_type AS tobevpn.promocode_reward_type), :reward,
                        :plan_snapshot, :reset_traffic, :target_subscription_id,
                        :status, :remote_action, 1,
                        statement_timestamp() + CAST(:lease AS interval))
                RETURNING {_COLUMNS}
            """).bindparams(bindparam("plan_snapshot", type_=JSONB(none_as_null=True))),
            {
                "promocode_id": data.promocode_id,
                "user_id": data.user_id,
                "request_id": data.request_id,
                "code": data.code,
                "reward_type": data.reward_type.value,
                "reward": data.reward,
                "plan_snapshot": data.plan_snapshot,
                "reset_traffic": data.reset_traffic,
                "target_subscription_id": data.target_subscription_id,
                "status": "REQUIRES_REVIEW" if lease is not None else "APPLIED",
                "remote_action": self._remote_action(data) if lease is not None else "NONE",
                "lease": lease,
            },
        )
        return self._to_dto(result.mappings().one())

    async def claim(self, activation_id: int, *, lease: timedelta) -> Optional[DeviceActivationDto]:
        """For the customer asking again: an attempt that failed needn't wait for its
        turn, one still running isn't disturbed."""
        result = await self._session.execute(
            text(f"""
                UPDATE tobevpn.promocode_activations
                   SET next_retry_at = statement_timestamp() + CAST(:lease AS interval),
                       last_error = NULL
                 WHERE id = :id AND {_OWN_RESERVATION}
                   AND (last_error IS NOT NULL OR next_retry_at <= statement_timestamp())
                RETURNING {_COLUMNS}
            """),
            {"id": activation_id, "lease": lease},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def claim_due(self, *, lease: timedelta) -> Optional[DeviceActivationDto]:
        result = await self._session.execute(
            text(f"""
                UPDATE tobevpn.promocode_activations
                   SET next_retry_at = statement_timestamp() + CAST(:lease AS interval),
                       last_error = NULL, attempt_count = attempt_count + 1
                 WHERE id = (SELECT id FROM tobevpn.promocode_activations
                              WHERE {_OWN_RESERVATION}
                                AND next_retry_at <= statement_timestamp()
                              ORDER BY next_retry_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING {_COLUMNS}
            """),
            {"lease": lease},
        )
        row = result.mappings().one_or_none()
        return self._to_dto(row) if row is not None else None

    async def mark_applied(self, activation_id: int) -> bool:
        return await self._changed(
            f"""
            UPDATE tobevpn.promocode_activations
               SET status = 'APPLIED', next_retry_at = NULL, last_error = NULL
             WHERE id = :id AND {_OWN_RESERVATION}
            """,
            {"id": activation_id},
        )

    async def schedule_retry(
        self, activation_id: int, error: str, delay: Optional[timedelta]
    ) -> None:
        """Without a delay the reservation is left for a person to settle."""
        await self._changed(
            f"""
            UPDATE tobevpn.promocode_activations
               SET last_error = :error,
                   next_retry_at = statement_timestamp() + CAST(:delay AS interval)
             WHERE id = :id AND {_OWN_RESERVATION}
            """,
            {"id": activation_id, "error": error, "delay": delay},
        )

    async def release(self, activation_id: int) -> None:
        await self._changed(
            f"DELETE FROM tobevpn.promocode_activations WHERE id = :id AND {_OWN_RESERVATION}",
            {"id": activation_id},
        )

    async def is_reward_started(self, key: str) -> bool:
        """Whether the shop pinned or finished the purchase behind this key."""
        found = await self._session.scalar(
            text("""
                SELECT EXISTS (SELECT FROM public.subscription_purchase_idempotency
                                WHERE key = :key AND (subscription_id IS NOT NULL
                                                      OR renew_expire_at IS NOT NULL))
            """),
            {"key": key},
        )
        return bool(found)

    async def is_traffic_reset(self, key: str) -> bool:
        found = await self._session.scalar(
            text("""
                SELECT EXISTS (SELECT FROM public.credit_segments
                                WHERE payment_key = :key AND traffic_reset_at IS NOT NULL)
            """),
            {"key": key},
        )
        return bool(found)

    async def _changed(self, statement: str, values: dict[str, object]) -> bool:
        result = await self._session.execute(text(statement), values)
        return cast(CursorResult, result).rowcount > 0

    def _remote_action(self, data: CreateDeviceActivationDto) -> str:
        # the old service reads these rows too and fails on a name it doesn't know
        if data.reward_type is PromocodeRewardType.SUBSCRIPTION:
            return "CREATE_SUBSCRIPTION"
        return "UPDATE_SUBSCRIPTION"

    def _to_dto(self, row: RowMapping) -> DeviceActivationDto:
        return DeviceActivationDto.model_validate(dict(row))

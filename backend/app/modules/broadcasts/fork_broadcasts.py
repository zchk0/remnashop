"""Keep imported campaigns from reusing delivery jobs or silently broadening their audience."""

from sqlalchemy import text

from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError, ValidationError
from app.modules.broadcasts.dto import BroadcastDto
from app.modules.broadcasts.repository import BroadcastRepository


async def require_safe_campaign(
    repository: BroadcastRepository, broadcast: BroadcastDto, *, send: bool = False
) -> None:
    session = repository.session
    if not await session.scalar(text("SELECT to_regclass('fork_import.source_rows') IS NOT NULL")):
        return
    row = (
        await session.execute(
            text("""
                SELECT s.data->>'status' AS status, s.data->>'audience' AS audience,
                       s.data#>>'{payload,media}' IS NOT NULL AS media_required,
                       s.data->>'exclude_registered_older_than_days' IS NOT NULL
                         OR coalesce(s.data->'excluded_telegram_ids','[]')<>'[]'::jsonb
                         OR EXISTS (SELECT FROM fork_import.source_rows d
                            WHERE d.kind IN ('broadcast_deliveries',
                                             'broadcast_recipient_deliveries')
                              AND d.data->>'campaign_id'=s.data->>'campaign_id') AS review_required
                FROM fork_import.id_map m JOIN fork_import.source_rows s
                  ON s.kind=m.source_table AND s.key=m.source_id::text
                WHERE m.source_table='broadcasts' AND m.target_table='broadcasts'
                  AND m.target_id=:id
            """),
            {"id": broadcast.id},
        )
    ).one_or_none()
    if row is None:
        return
    if (
        not send
        or row.status != "DRAFT"
        or row.review_required
        or row.audience != "AVAILABLE_TASKS"
        or not broadcast.audience.available_tasks
    ):
        raise ConflictError(
            "The imported campaign needs a new campaign with a reviewed audience",
            code=ErrorCode.BROADCAST_IMPORTED_REVIEW,
        )
    if row.media_required and not broadcast.media_extension:
        raise ValidationError(
            "Upload the original attachment before sending this imported draft",
            code=ErrorCode.BROADCAST_IMPORTED_MEDIA,
        )

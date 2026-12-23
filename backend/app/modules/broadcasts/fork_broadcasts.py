"""Keep imported campaigns from reusing delivery jobs or silently broadening their audience."""

from typing import Final, Optional

from sqlalchemy import text

from app.core.enums import BroadcastMediaType
from app.core.error_codes import ErrorCode
from app.core.exceptions import ConflictError, ValidationError
from app.modules.broadcasts.dto import BroadcastAudienceDto, BroadcastDto, ImportedCampaignDto
from app.modules.broadcasts.imported_receipts import IMPORTED_CAMPAIGN, has_imported_shop
from app.modules.broadcasts.repository import BroadcastRepository

# the old audiences that mean the same here
_AUDIENCES: Final[dict[str, BroadcastAudienceDto]] = {
    "ALL": BroadcastAudienceDto(),
    "AVAILABLE_TASKS": BroadcastAudienceDto(available_tasks=True),
}
_MEDIA: Final[frozenset[str]] = frozenset(BroadcastMediaType)


async def require_safe_campaign(
    repository: BroadcastRepository, broadcast: BroadcastDto, *, send: bool = False
) -> None:
    session = repository.session
    if not await has_imported_shop(session):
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


async def find_imported_campaign(
    repository: BroadcastRepository, broadcast_id: int
) -> Optional[ImportedCampaignDto]:
    """What a repeat needs from the old bot's record: the import turned the audience
    into the list of its recipients and left the attachment out."""
    session = repository.session
    if not await has_imported_shop(session):
        return None
    row = (
        await session.execute(
            text(f"""
                WITH campaign AS ({IMPORTED_CAMPAIGN})
                SELECT s.data->>'audience' AS audience,
                       coalesce(s.data->>'channel','TELEGRAM') AS channel,
                       s.data->>'exclude_registered_older_than_days' IS NOT NULL
                         OR coalesce(s.data->'excluded_telegram_ids','[]')
                            NOT IN ('[]'::jsonb,'null'::jsonb) AS narrowed,
                       s.data#>>'{{payload,media_type}}' AS media_type,
                       s.data#>>'{{payload,media,kind}}' AS media_kind,
                       s.data#>>'{{payload,media,value}}' AS media_value,
                       (SELECT min(b.id) FROM public.broadcasts b
                          JOIN fork_import.id_map bm ON bm.source_table='broadcasts'
                           AND bm.target_table='broadcasts' AND bm.target_id=b.id
                          JOIN fork_import.source_rows bs ON bs.kind='broadcasts'
                           AND bs.key=bm.source_id::text
                         WHERE coalesce(bs.data->>'campaign_id',bs.data->>'task_id')
                             =(SELECT * FROM campaign)) AS first_id
                FROM fork_import.id_map m JOIN fork_import.source_rows s
                  ON s.kind=m.source_table AND s.key=m.source_id::text
                WHERE m.source_table='broadcasts' AND m.target_table='broadcasts'
                  AND m.target_id=:id
            """),
            {"id": broadcast_id},
        )
    ).one_or_none()
    if row is None:
        return None
    audience = _AUDIENCES.get(row.audience)
    has_media = row.media_value is not None
    if (
        audience is None
        or row.narrowed
        or row.channel != "TELEGRAM"
        or (has_media and (row.media_kind.lower() != "file_id" or row.media_type not in _MEDIA))
    ):
        raise ConflictError(
            "The imported campaign needs a new campaign with a reviewed audience",
            code=ErrorCode.BROADCAST_IMPORTED_REVIEW,
        )
    return ImportedCampaignDto(
        first_broadcast_id=row.first_id,
        audience=audience,
        media_type=BroadcastMediaType(row.media_type) if has_media else None,
        media_file_id=row.media_value,
    )

from typing import Final, Optional

from sqlalchemy import BigInteger, ColumnElement, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.models.user import User

# the campaign of an imported broadcast; the old bot shared it between repeats
IMPORTED_CAMPAIGN: Final[str] = """
    SELECT coalesce(s.data->>'campaign_id', s.data->>'task_id')
    FROM fork_import.id_map m JOIN fork_import.source_rows s
      ON s.kind=m.source_table AND s.key=m.source_id::text
    WHERE m.source_table='broadcasts' AND m.target_table='broadcasts' AND m.target_id=:id
"""


async def has_imported_shop(session: AsyncSession) -> bool:
    return bool(
        await session.scalar(text("SELECT to_regclass('fork_import.source_rows') IS NOT NULL"))
    )


async def imported_receipts(
    session: AsyncSession, broadcast_id: int
) -> Optional[ColumnElement[bool]]:
    """Customers the old bot delivered the campaign to. Its receipts outlive the
    messages of deleted broadcasts; None when the broadcast isn't an imported one."""
    if not await has_imported_shop(session):
        return None
    campaign = await session.scalar(text(IMPORTED_CAMPAIGN), {"id": broadcast_id})
    if campaign is None:
        return None
    receipts = (
        text("""
            SELECT (data->>'telegram_id')::bigint AS telegram_id FROM fork_import.source_rows
            WHERE kind='broadcast_deliveries' AND data->>'campaign_id'=:campaign
        """)
        .bindparams(bindparam("campaign", campaign))
        .columns(telegram_id=BigInteger)
        .subquery()
    )
    return User.telegram_id.in_(receipts.select())

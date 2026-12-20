"""Keep merges from detaching fork data whose ownership is not reassigned upstream."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.error_codes import ErrorCode
from app.core.exceptions import ValidationError


async def require_safe_merge(session: AsyncSession, source: int, target: int) -> None:
    has_state = await session.scalar(
        text("""
            SELECT EXISTS (
                SELECT FROM tobevpn.linked_devices d
                JOIN public.users u ON u.telegram_id=d.telegram_id
                WHERE u.id IN (:source, :target)
            ) OR EXISTS (
                SELECT FROM tobevpn.platega_mandates
                WHERE user_id IN (:source, :target) AND status IN
                    ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING')
            ) OR EXISTS (
                SELECT FROM tobevpn.channel_claims WHERE user_id=:source
            ) OR EXISTS (
                SELECT FROM tobevpn.promocode_activations WHERE user_id=:source
            ) OR EXISTS (
                SELECT FROM tobevpn.yearly_reward_grants WHERE user_id=:source
            ) OR EXISTS (
                SELECT FROM tobevpn.tobevpn_notification_recipients WHERE user_id=:source
            ) OR EXISTS (
                SELECT FROM tobevpn.profile WHERE user_id=:source AND
                    (billing_email IS NOT NULL OR is_language_manual OR is_rules_accepted
                     OR ad_link_id IS NOT NULL)
            )
        """),
        {"source": source, "target": target},
    )
    if has_state:
        raise ValidationError(
            "The accounts have ToBeVPN data or open Platega autopay requiring a separate transfer",
            code=ErrorCode.MERGE_FORK_DATA,
        )

from collections.abc import Sequence
from datetime import datetime
from typing import Optional

from remnapy import RemnawaveSDK
from remnapy.models import UserResponseDto

from app.core.actor import Actor
from app.core.enums import SubscriptionStatus
from app.modules.plans import PlanDto
from app.modules.subscriptions.dto import PanelCandidateDto, PanelCandidateState, PanelMatch
from app.modules.subscriptions.panel import is_tobevpn_device_trial
from app.modules.subscriptions.panel_config import panel_config
from app.modules.subscriptions.panel_sync import import_snapshot, is_recent_panel_user
from app.modules.subscriptions.repository import SubscriptionRepository
from app.modules.users import UserDto, UserRepository, visible_user


async def panel_users_where(
    sdk: RemnawaveSDK, *, telegram_id: Optional[int] = None, email: Optional[str] = None
) -> list[UserResponseDto]:
    """Panel users with this exact Telegram id or email, every page."""
    found: list[UserResponseDto] = []
    cursor: Optional[int] = None
    while True:
        page = await sdk.users.get_users_stream(
            cursor=cursor,
            telegram_id=str(telegram_id) if telegram_id is not None else None,
            email=email,
        )
        found.extend(page.users)
        if not page.has_more or page.next_cursor is None:
            return found
        cursor = int(page.next_cursor)


def contact_matches(user: UserResponseDto, customer: UserDto) -> list[PanelMatch]:
    matches = []
    if customer.telegram_id is not None and user.telegram_id == customer.telegram_id:
        matches.append(PanelMatch.TELEGRAM_ID)
    if customer.email and user.email and user.email.lower() == customer.email:
        matches.append(PanelMatch.EMAIL)
    return matches


async def panel_candidate(
    subscription_repository: SubscriptionRepository,
    user_repository: UserRepository,
    actor: Actor,
    user: UserResponseDto,
    customer: UserDto,
    matched_by: list[PanelMatch],
    plans: Sequence[PlanDto],
    now: datetime,
) -> Optional[PanelCandidateDto]:
    """A panel user as the per-customer sync shows it, None when it belongs to
    staff the actor can't see; call inside a unit of work."""
    if is_tobevpn_device_trial(user.username):
        return None
    linked = await subscription_repository.find_by_remnawave_user_id(user.id)
    if linked is not None and linked.status is SubscriptionStatus.DELETED:
        linked = None
    if linked is not None and linked.user_id != customer.id:
        holder = await user_repository.find_by_id(linked.user_id)
        if visible_user(actor, holder) is None:
            return None
    if linked is not None:
        state = (
            PanelCandidateState.LINKED_HERE
            if linked.user_id == customer.id
            else PanelCandidateState.LINKED_ELSEWHERE
        )
    elif is_recent_panel_user(user, now):
        state = PanelCandidateState.RECENT
    else:
        state = PanelCandidateState.FREE
    config = panel_config(user)
    return PanelCandidateDto(
        remnawave_user_id=user.id,
        username=user.username,
        status=SubscriptionStatus(user.status),
        expire_at=user.expire_at,
        traffic_limit=config.traffic_limit,
        device_limit=config.device_limit,
        tag=config.tag,
        telegram_id=user.telegram_id,
        email=user.email,
        matched_by=matched_by,
        state=state,
        linked_user_id=linked.user_id if linked else None,
        linked_subscription_id=linked.id if linked else None,
        plan_name=import_snapshot(user, plans).name,
    )

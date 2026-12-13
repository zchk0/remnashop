from datetime import datetime, timedelta

from src.application.common import Notifier, Remnawave
from src.application.common.dao import (
    PlanDao,
    SettingsDao,
    SubscriptionDao,
    TransactionDao,
    UserDao,
)
from src.application.common.uow import UnitOfWork
from src.application.dto import MessagePayloadDto, SubscriptionDto
from src.application.dto.settings import ExtraSettingsDto
from src.core.enums import SubscriptionStatus
from src.core.utils.panel_identity import subscription_ref
from src.core.utils.time import datetime_now, shop_zone


def same_instant(a: datetime, b: datetime | None) -> bool:
    return b is not None and abs(a - b) < timedelta(milliseconds=1)


def expiry_action(sub: SubscriptionDto, config: ExtraSettingsDto, now: datetime) -> str | None:
    if sub.status == SubscriptionStatus.DELETED:
        return None
    if sub.grace_until:
        return "end" if sub.grace_until <= now else None
    if (
        sub.is_unlimited
        or sub.expire_at > now
        or sub.status
        not in {SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED, SubscriptionStatus.LIMITED}
    ):
        return None
    if (
        config.grace_enabled
        and not sub.is_trial
        and now - sub.expire_at < timedelta(days=1)
        and (not sub.grace_ended_at or sub.expire_at > sub.grace_ended_at)
    ):
        return "enter"
    ended = max(sub.expire_at, sub.grace_ended_at or sub.expire_at)
    if not config.expiry_disable_enabled or (
        sub.expiry_disable_handled_at and sub.expiry_disable_handled_at >= ended
    ):
        return None
    disable = ended + timedelta(days=config.expiry_disable_after_days)
    if disable <= now:
        return "disable"
    if (
        config.expiry_disable_warn_days
        and disable - now <= timedelta(days=config.expiry_disable_warn_days)
        and (not sub.expiry_disable_warned_at or sub.expiry_disable_warned_at < ended)
    ):
        return "warn"
    return None


async def eligible_for_grace(sub: SubscriptionDto, plans: PlanDao, orders: TransactionDao) -> bool:
    plan = await plans.get_by_id(sub.plan_snapshot.id)
    if (
        not plan
        or not plan.renewable
        or not any(p.price > 0 for d in plan.durations for p in d.prices)
    ):
        return False
    return bool(
        sub.created_at
        and await orders.has_paid_subscription(sub.user_id, sub.id, plan.id, sub.created_at)
    )


async def apply_expiry(
    sub: SubscriptionDto,
    config: ExtraSettingsDto,
    now: datetime,
    panel: Remnawave,
    plans: PlanDao,
    orders: TransactionDao,
) -> str | None:
    """Caller holds the owner and subscription locks, in that order."""
    action = expiry_action(sub, config, now)
    if not action or (action == "enter" and not await eligible_for_grace(sub, plans, orders)):
        return None
    ref = subscription_ref(sub)
    remote = await panel.get_user_by_uuid(ref)
    if not remote:
        return None
    remote_status = SubscriptionStatus(remote.status)
    if action == "end":
        # A manual grant on the panel supersedes the temporary configuration.
        if remote.expire_at > now and not same_instant(remote.expire_at, sub.grace_until):
            sub.expire_at = remote.expire_at
            sub.status = remote_status
            sub.grace_until = None
            sub.term_anchor_day = None
            return None
        await panel.set_grace_access(sub, None)
        sub.grace_ended_at = sub.grace_until
        sub.grace_until = None
        sub.status = (
            SubscriptionStatus.DISABLED
            if remote_status == SubscriptionStatus.DISABLED
            else SubscriptionStatus.EXPIRED
        )
        return "end" if sub.status == SubscriptionStatus.EXPIRED else None
    if remote.expire_at > now or remote_status == SubscriptionStatus.DISABLED:
        return None
    if not (
        same_instant(remote.expire_at, sub.expire_at)
        or same_instant(remote.expire_at, sub.grace_ended_at)
    ):
        return None
    if action == "enter":
        await _enter(sub, config, now, panel)
    elif action == "disable":
        await panel.disable_user(ref)
        sub.status = SubscriptionStatus.DISABLED
        sub.expiry_disable_handled_at = now
        sub.expiry_disabled_at = now
    else:
        sub.status = SubscriptionStatus.EXPIRED
        sub.expiry_disable_warned_at = now
    return action


async def _enter(
    sub: SubscriptionDto, config: ExtraSettingsDto, now: datetime, panel: Remnawave
) -> None:
    ref = subscription_ref(sub)
    sub.grace_started_at = now
    sub.grace_until = now + timedelta(days=config.grace_days)
    try:
        await panel.set_grace_access(sub, config)
    except Exception:
        # Lost response: accept only the exact expiry written by this attempt.
        reread = await panel.get_user_by_uuid(ref)
        if not reread or not same_instant(reread.expire_at, sub.grace_until):
            raise
    sub.status = SubscriptionStatus.ACTIVE
    await panel.drop_connections(ref)


class ExpiryService:
    def __init__(
        self,
        subscriptions: SubscriptionDao,
        users: UserDao,
        orders: TransactionDao,
        plans: PlanDao,
        panel: Remnawave,
        notifier: Notifier,
        uow: UnitOfWork,
        settings: SettingsDao,
    ) -> None:
        self.subscriptions = subscriptions
        self.users = users
        self.plans = plans
        self.orders = orders
        self.panel = panel
        self.notifier = notifier
        self.uow = uow
        self.settings = settings

    async def check(self, owner: int, idx: int) -> bool:
        """Return whether a webhook should suppress the ordinary expiry notification."""
        async with self.uow:
            sub = await self.subscriptions.lock_owned(owner, idx)
            if sub is None:
                await self.uow.commit()
                return True
            settings = await self.settings.get_fresh()
            cfg = settings.extra
            action = await apply_expiry(
                sub, cfg, datetime_now(), self.panel, self.plans, self.orders
            )
            if sub.changed_data:
                await self.subscriptions.update(sub)
            await self.uow.commit()
        if action and (user := await self.users.get_by_id(owner)):
            disable_at = max(sub.expire_at, sub.grace_ended_at or sub.expire_at) + timedelta(
                days=cfg.expiry_disable_after_days
            )
            await self.notifier.notify_user(
                user,
                payload=MessagePayloadDto(
                    i18n_key=f"ntf-expiry-{action}",
                    i18n_kwargs={
                        "subscription_id": idx,
                        "days": cfg.grace_days,
                        "disable_date": disable_at.astimezone(
                            shop_zone(settings.notifications.shop_timezone)
                        ).strftime("%d.%m.%Y"),
                    },
                ),
            )
        return bool(
            action
            or sub.grace_until
            or sub.expire_at > datetime_now()
            or sub.grace_ended_at
            and sub.expire_at <= sub.grace_ended_at
        )

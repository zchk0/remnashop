from uuid import UUID

from src.application.common import Remnawave
from src.application.common.dao import SettingsDao, SubscriptionDao, UserDao
from src.application.common.delivery import Delivery
from src.core.enums import BlacklistSubscriptionAction, SubscriptionStatus
from src.core.utils.panel_identity import subscription_ref


class BlacklistSubscriptions:
    """One profile per outbox entry. DeliveryWorker commits the changes and result together."""

    def __init__(
        self,
        users: UserDao,
        subscriptions: SubscriptionDao,
        settings: SettingsDao,
        panel: Remnawave,
    ) -> None:
        self.users = users
        self.subscriptions = subscriptions
        self.settings = settings
        self.panel = panel

    async def apply(self, job: Delivery) -> str:
        data = job.payload
        action = BlacklistSubscriptionAction(data["action"])
        rules = (await self.settings.get_fresh()).blacklist
        if action == BlacklistSubscriptionAction.NONE or rules.subscription_action != action:
            return "skipped"
        if not await self.users.lock_source_block(job.user_id, UUID(data["block_id"])):
            return "skipped"
        sub = await self.subscriptions.lock_owned(job.user_id, data["subscription_id"])
        if not sub or sub.status == SubscriptionStatus.DELETED:
            return "skipped"
        ref = subscription_ref(sub)
        if str(ref) != data["reference"]:
            return "skipped"
        if action == BlacklistSubscriptionAction.DELETE:
            if not await self.panel.delete_user(ref) and await self.panel.get_user_by_uuid(ref):
                raise RuntimeError("Panel rejected profile deletion")
            main = await self.subscriptions.get_current(job.user_id)
            if main and main.id == sub.id:
                await self.users.clear_current_subscription(job.user_id)
            sub.status = SubscriptionStatus.DELETED
        elif action == BlacklistSubscriptionAction.DISABLE:
            if sub.status != SubscriptionStatus.DISABLED:
                await self.panel.disable_user(ref)
            sub.status = SubscriptionStatus.DISABLED
        sub.disabled_by_channel_leave = False
        sub.expiry_disabled_at = None
        sub.grace_until = None
        await self.subscriptions.update(sub)
        return "done"

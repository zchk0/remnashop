from typing import Optional

from loguru import logger
from remnapy.models import UserResponseDto

from app.core.enums import SubscriptionStatus
from app.modules.subscriptions import SubscriptionRepository
from app.modules.tobevpn.device_subscriptions import DeviceSubscriptions
from app.modules.tobevpn.dto import DeviceLinkSyncDto
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.users import UserDto


class DeviceLinkSync:
    """Writes a panel user's new link to the account's devices and to the subscription it is of.
    Called inside the caller's transaction, after `lock_account`."""

    def __init__(
        self,
        linked_devices: LinkedDeviceRepository,
        subscriptions: SubscriptionRepository,
        device_subscriptions: DeviceSubscriptions,
    ) -> None:
        self._linked_devices = linked_devices
        self._subscriptions = subscriptions
        self._device_subscriptions = device_subscriptions

    async def apply(
        self,
        telegram_id: int,
        owner: Optional[UserDto],
        panel_user: UserResponseDto,
        *,
        except_device_id: Optional[str] = None,
    ) -> DeviceLinkSyncDto:
        moved = await self._linked_devices.move_account(
            telegram_id,
            panel_user_id=panel_user.id,
            short_uuid=panel_user.short_uuid,
            except_device_id=except_device_id,
        )
        subscription = await self._subscriptions.find_by_remnawave_user_id_for_update(panel_user.id)
        # its panel user may outlive a subscription deleted in the shop
        if subscription is not None and subscription.status is SubscriptionStatus.DELETED:
            subscription = None
        changed = subscription is not None and subscription.url != panel_user.subscription_url
        if subscription is not None and changed:
            subscription = await self._subscriptions.set_url(
                subscription.id, panel_user.subscription_url
            )
        if owner is None or subscription is None or subscription.user_id != owner.id:
            subscription = None
            logger.warning(f"No subscription of telegram '{telegram_id}' for the new link")
        return DeviceLinkSyncDto(
            subscription=(
                await self._device_subscriptions.describe(subscription)
                if subscription is not None
                else None
            ),
            url_changed=changed,
            devices_updated=moved,
        )

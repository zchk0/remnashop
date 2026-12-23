from typing import Optional

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.exceptions import NotFoundError
from remnapy.models import UserResponseDto
from remnapy.models.hwid import DeleteUserHwidDeviceRequestDto

from app.core.db.uow import UnitOfWork
from app.core.ports import EventPublisher
from app.core.utils.time import datetime_now
from app.modules.subscriptions import SubscriptionRepository
from app.modules.tobevpn.device_subscriptions import DeviceSubscriptions
from app.modules.tobevpn.dto import DeviceLinkResetDto, UnlinkDeviceDto, UnlinkedDeviceDto
from app.modules.tobevpn.events import DeviceLinkResetEvent
from app.modules.tobevpn.exceptions import (
    DeviceLinkedElsewhereError,
    DeviceNotLinkedError,
    DeviceProfileMissingError,
)
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_profile, panel_call
from app.modules.tobevpn.repository import DeviceSessionRepository
from app.modules.users import UserRepository


class UnlinkDeviceUseCase:
    """Every step may be repeated, so the apps can retry a failed call."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        linked_devices: LinkedDeviceRepository,
        sessions: DeviceSessionRepository,
        users: UserRepository,
        subscriptions: SubscriptionRepository,
        device_subscriptions: DeviceSubscriptions,
        uow: UnitOfWork,
        event_publisher: EventPublisher,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._linked_devices = linked_devices
        self._sessions = sessions
        self._users = users
        self._subscriptions = subscriptions
        self._device_subscriptions = device_subscriptions
        self._uow = uow
        self._event_publisher = event_publisher

    async def execute(self, data: UnlinkDeviceDto) -> UnlinkedDeviceDto:
        async with panel_call("the customer's devices"):
            profile = await find_profile(self._remnawave_sdk, data.telegram_id)
            if profile is not None:
                listed = await self._remnawave_sdk.hwid.get_hwid_user(profile.id)
        if profile is None:
            raise DeviceProfileMissingError
        if all(device.hwid != data.device_id for device in listed.devices):
            raise DeviceNotLinkedError
        async with self._uow:
            linked = await self._linked_devices.find(data.device_id)
        if linked is not None and linked.telegram_id not in (None, data.telegram_id):
            raise DeviceLinkedElsewhereError

        # the unlinked device still knows the old link; its own user keeps theirs
        link_reset = (
            await self._reset_link(profile, data)
            if data.reset_subscription and data.device_id != data.session.device_id
            else None
        )
        # a lost answer to the removal must not leave the device linked; the caller's own
        # session goes last, or there would be nobody to repeat the request
        is_own = data.device_id == data.session.device_id
        if not is_own:
            await self._forget(data)
        remaining = await self._remove_from_panel(profile.id, data.device_id)
        if is_own:
            await self._forget(data)
        logger.info(f"Device unlinked in the app from telegram '{data.telegram_id}'")
        if data.reset_subscription:
            return UnlinkedDeviceDto(
                remaining_devices=remaining,
                link_reset=link_reset,
                subscription_url=link_reset.url if link_reset is not None else None,
                subscription=link_reset.subscription if link_reset is not None else None,
            )
        async with self._uow:
            current = await self._device_subscriptions.find_current(data.telegram_id)
        return UnlinkedDeviceDto(
            remaining_devices=remaining,
            link_reset=None,
            subscription_url=profile.subscription_url,
            subscription=current,
        )

    async def _reset_link(
        self, profile: UserResponseDto, data: UnlinkDeviceDto
    ) -> DeviceLinkResetDto:
        async with self._uow:
            await self._linked_devices.lock_account(data.telegram_id)
            # under the lock: of two resets at once the later link must be the one saved
            async with panel_call("a new link"):
                revoked = await self._remnawave_sdk.users.revoke_user_subscription(profile.id)
            moved = await self._linked_devices.move_account(
                data.telegram_id,
                panel_user_id=revoked.id,
                short_uuid=revoked.short_uuid,
                except_device_id=data.device_id,
            )
            user = await self._users.find_by_telegram_id(data.telegram_id)
            subscription = await self._subscriptions.find_by_remnawave_user_id_for_update(
                revoked.id
            )
            changed = subscription is not None and subscription.url != revoked.subscription_url
            if subscription is not None and changed:
                subscription = await self._subscriptions.set_url(
                    subscription.id, revoked.subscription_url
                )
            notified = False
            if user is None or subscription is None or subscription.user_id != user.id:
                subscription = None
                logger.warning(f"No subscription of telegram '{data.telegram_id}' for the new link")
            else:
                notified = not (user.is_blocked or user.is_bot_blocked)
                await self._event_publisher.publish(
                    DeviceLinkResetEvent(user=user, subscription_id=subscription.id)
                )
            described = (
                await self._device_subscriptions.describe(subscription)
                if subscription is not None
                else None
            )
        return DeviceLinkResetDto(
            url=revoked.subscription_url,
            subscription=described,
            url_changed=changed,
            devices_updated=moved,
            customer_notified=notified,
        )

    async def _remove_from_panel(self, panel_user_id: int, device_id: str) -> Optional[int]:
        async with panel_call("the device's removal"):
            try:
                left = await self._remnawave_sdk.hwid.delete_hwid_to_user(
                    DeleteUserHwidDeviceRequestDto(user_id=panel_user_id, hwid=device_id)
                )
            except NotFoundError:
                return None
        return int(left.total)

    async def _forget(self, data: UnlinkDeviceDto) -> None:
        async with self._uow:
            await self._linked_devices.lock_account(data.telegram_id)
            linked = await self._linked_devices.find_for_update(data.device_id)
            # signed in to another account while the panel was answering
            if linked is not None and linked.telegram_id not in (None, data.telegram_id):
                return
            await self._linked_devices.unlink(data.device_id)
            await self._sessions.revoke(data.device_id, datetime_now())

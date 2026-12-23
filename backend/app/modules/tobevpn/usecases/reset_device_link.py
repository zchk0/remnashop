from contextlib import suppress
from dataclasses import replace
from typing import Optional

from loguru import logger
from remnapy import RemnawaveSDK
from remnapy.exceptions import NotFoundError
from remnapy.models import UserResponseDto

from app.core.db.uow import UnitOfWork
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import DeviceSessionDto, ResetDeviceLinkDto
from app.modules.tobevpn.exceptions import DeviceNotLinkedError, DeviceProfileMissingError
from app.modules.tobevpn.link_sync import DeviceLinkSync
from app.modules.tobevpn.linked_device_repository import LinkedDeviceRepository
from app.modules.tobevpn.panel import find_by_short_uuid, find_panel_user, panel_call
from app.modules.tobevpn.traffic_reset import next_panel_reset
from app.modules.users import UserRepository


class ResetDeviceLinkUseCase:
    """A new subscription link; the old one stops working everywhere."""

    def __init__(
        self,
        remnawave_sdk: RemnawaveSDK,
        linked_devices: LinkedDeviceRepository,
        link_sync: DeviceLinkSync,
        users: UserRepository,
        uow: UnitOfWork,
    ) -> None:
        self._remnawave_sdk = remnawave_sdk
        self._linked_devices = linked_devices
        self._link_sync = link_sync
        self._users = users
        self._uow = uow

    async def execute(self, session: DeviceSessionDto) -> ResetDeviceLinkDto:
        telegram_id = session.telegram_id
        if telegram_id is None or session.short_uuid is None:
            raise DeviceNotLinkedError
        async with self._uow:
            await self._linked_devices.lock_account(telegram_id)
            device = await self._linked_devices.find_for_update(session.device_id)
            if device is None or device.telegram_id != telegram_id:
                raise DeviceNotLinkedError
            # under the lock: of two resets at once the later link must be the one saved
            panel_user = await self._renew(session, session.short_uuid)
            owner = await self._users.find_by_telegram_id(telegram_id)
            synced = await self._link_sync.apply(telegram_id, owner, panel_user)
        subscription = synced.subscription
        if subscription is not None:
            subscription = replace(
                subscription, next_traffic_reset_at=next_panel_reset(panel_user, datetime_now())
            )
        return ResetDeviceLinkDto(
            panel_user_id=panel_user.id,
            short_uuid=panel_user.short_uuid,
            telegram_id=panel_user.telegram_id,
            traffic_limit_bytes=int(panel_user.traffic_limit_bytes or 0),
            traffic_used_bytes=int(panel_user.user_traffic.used_traffic_bytes),
            max_devices=panel_user.hwid_device_limit or 0,
            subscription_url=panel_user.subscription_url,
            subscription=subscription,
            url_changed=synced.url_changed,
            devices_updated=synced.devices_updated,
        )

    async def _renew(self, session: DeviceSessionDto, short_uuid: str) -> UserResponseDto:
        async with panel_call("the user of the link", share=0.4):
            user = (
                await find_panel_user(self._remnawave_sdk, session.panel_user_id)
                if session.panel_user_id is not None
                else await find_by_short_uuid(self._remnawave_sdk, short_uuid)
            )
        if user is None:
            raise DeviceProfileMissingError
        # given to another account in the panel
        if user.telegram_id not in (None, session.telegram_id):
            raise DeviceNotLinkedError
        if user.short_uuid != short_uuid:
            # the link the app wants gone is gone: the answer to an earlier reset was lost
            logger.info(f"Link of panel user '{user.id}' was reset already")
            return user
        renewed: Optional[UserResponseDto] = None
        async with panel_call("a new link", share=0.6):
            # deleted from the panel meanwhile
            with suppress(NotFoundError):
                renewed = await self._remnawave_sdk.users.revoke_user_subscription(user.id)
        if renewed is None:
            raise DeviceProfileMissingError
        logger.info(f"Link of panel user '{user.id}' reset in the app")
        return renewed

from dataclasses import dataclass

from src.application.common import Interactor, Remnawave
from src.application.common.dao import SubscriptionDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import UserDto
from src.core.utils.panel_identity import subscription_ref

DEVICE_NAME_MAX_LENGTH = 32


@dataclass(frozen=True)
class RenameDeviceDto:
    hwid: str
    name: str | None
    subscription_id: int | None = None


class DeviceUnavailableError(ValueError):
    pass


class RenameDevice(Interactor[RenameDeviceDto, None]):
    required_permission = Permission.PUBLIC

    def __init__(
        self, subscription_dao: SubscriptionDao, remnawave: Remnawave, uow: UnitOfWork
    ) -> None:
        self.subscription_dao = subscription_dao
        self.remnawave = remnawave
        self.uow = uow

    async def _execute(self, actor: UserDto, data: RenameDeviceDto) -> None:
        visible = "".join(char for char in data.name or "" if char.isprintable() or char.isspace())
        name = " ".join(visible.split())
        if len(name) > DEVICE_NAME_MAX_LENGTH:
            raise ValueError("Device name is too long")

        async with self.uow:
            subscription = await self.subscription_dao.get_current(actor.id)
            if (
                subscription is None
                or not subscription.is_active
                or (data.subscription_id is not None and data.subscription_id != subscription.id)
            ):
                raise DeviceUnavailableError("The device subscription is unavailable")
            panel_ref = subscription_ref(subscription)
            devices = await self.remnawave.get_devices(panel_ref)
            if not any(device.hwid == data.hwid for device in devices):
                raise DeviceUnavailableError("The device is unavailable")
            current = await self.subscription_dao.get_current(actor.id, for_update=True)
            if (
                current is None
                or not current.is_active
                or current.id != subscription.id
                or subscription_ref(current) != panel_ref
            ):
                raise DeviceUnavailableError("The device subscription changed")

            await self.subscription_dao.set_device_name(subscription.id, data.hwid, name or None)
            await self.uow.commit()

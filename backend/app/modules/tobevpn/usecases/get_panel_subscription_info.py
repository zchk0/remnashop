import asyncio
from datetime import datetime
from typing import Optional

from remnapy import RemnawaveSDK

from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import PanelSubscriptionInfoDto
from app.modules.tobevpn.exceptions import DevicePanelError
from app.modules.tobevpn.panel import panel_read
from app.modules.tobevpn.traffic_reset import next_device_reset


class GetPanelSubscriptionInfoUseCase:
    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk

    async def execute(self, short_uuid: str) -> Optional[PanelSubscriptionInfoDto]:
        reset = asyncio.create_task(self._next_reset(short_uuid))
        try:
            async with panel_read("subscription"):
                info = await self._remnawave_sdk.subscription.get_subscription_info_by_short_uuid(
                    short_uuid
                )
            return PanelSubscriptionInfoDto(info=info, next_traffic_reset_at=await reset)
        except DevicePanelError:
            return None
        finally:
            reset.cancel()

    async def _next_reset(self, short_uuid: str) -> Optional[datetime]:
        try:
            async with panel_read("traffic reset"):
                user = await self._remnawave_sdk.users.get_user_by_short_uuid(short_uuid)
        except DevicePanelError:
            return None
        if not user.traffic_limit_bytes:
            return None
        return next_device_reset(
            user.traffic_limit_strategy, user.created_at, datetime_now(), user.last_traffic_reset_at
        )

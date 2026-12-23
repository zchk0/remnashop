from remnapy import RemnawaveSDK
from remnapy.models import UserResponseDto

from app.modules.subscriptions import panel_users_where
from app.modules.tobevpn.exceptions import DevicePanelError
from app.modules.tobevpn.panel import panel_read


class ListPanelUsersUseCase:
    """Every panel profile of the customer. The apps keep what they had on an empty list."""

    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk

    async def execute(self, telegram_id: int) -> list[UserResponseDto]:
        try:
            async with panel_read("users"):
                return await panel_users_where(self._remnawave_sdk, telegram_id=telegram_id)
        except DevicePanelError:
            return []

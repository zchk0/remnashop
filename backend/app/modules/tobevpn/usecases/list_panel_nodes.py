from remnapy import RemnawaveSDK
from remnapy.models import NodeResponseDto

from app.modules.tobevpn.exceptions import DevicePanelError
from app.modules.tobevpn.panel import panel_read


class ListPanelNodesUseCase:
    """The apps take countries and dead servers from it, and do without on an empty list."""

    def __init__(self, remnawave_sdk: RemnawaveSDK) -> None:
        self._remnawave_sdk = remnawave_sdk

    async def execute(self) -> list[NodeResponseDto]:
        try:
            async with panel_read("nodes"):
                return (await self._remnawave_sdk.nodes.get_all_nodes()).root
        except DevicePanelError:
            return []

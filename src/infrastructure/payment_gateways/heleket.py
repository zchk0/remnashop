from aiogram import Bot

from src.application.dto import PaymentGatewayDto
from src.application.dto.payment_gateway import HeleketGatewaySettingsDto
from src.core.config import AppConfig

from .cryptomus import CryptomusGateway


# https://doc.heleket.com/
class HeleketGateway(CryptomusGateway):
    API_BASE: str = "https://api.heleket.com"

    @property
    def api_base(self) -> str:
        settings = self.data.settings
        if not isinstance(settings, HeleketGatewaySettingsDto) or not settings.api_url:
            return self.API_BASE
        return settings.normalize_api_url(settings.api_url)

    NETWORKS = ["31.133.220.8"]

    def __init__(self, gateway: PaymentGatewayDto, bot: Bot, config: AppConfig) -> None:
        super().__init__(gateway, bot, config)

        if not isinstance(self.data.settings, HeleketGatewaySettingsDto):
            raise TypeError(
                f"Invalid settings type: expected {HeleketGatewaySettingsDto.__name__}, "
                f"got {type(self.data.settings).__name__}"
            )

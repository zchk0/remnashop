from typing import Final

from pydantic import Field, SecretStr

from app.core.config.base import BaseConfig

_WORKER: Final[str] = "worker"


class ToBeVpnConfig(BaseConfig, env_prefix="TOBEVPN_"):
    # the old device service reads the same variables; 0 keeps the trial plan's own limit
    anonymous_trial_traffic_gb: int = Field(default=0, ge=0)
    fcm_service_account_json: SecretStr = SecretStr("")
    # both services compare with the same word, so a typo leaves the old one in charge
    push_handler: str = "device"

    @property
    def is_push_handler(self) -> bool:
        return self.push_handler == _WORKER

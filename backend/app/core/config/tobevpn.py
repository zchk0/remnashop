from typing import Final

from pydantic import Field, SecretStr

from app.core.config.base import BaseConfig

_WORKER: Final[str] = "worker"


class ToBeVpnConfig(BaseConfig, env_prefix="TOBEVPN_"):
    # 0 keeps the trial plan's own limit
    anonymous_trial_traffic_gb: int = Field(default=0, ge=0)
    fcm_service_account_json: SecretStr = SecretStr("")
    # "device" while a Compose file of v1.2.1-zchk13 or older still runs the service that sends them
    push_handler: str = _WORKER

    @property
    def is_push_handler(self) -> bool:
        return self.push_handler == _WORKER

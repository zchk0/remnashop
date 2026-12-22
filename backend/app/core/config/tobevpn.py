from pydantic import Field

from app.core.config.base import BaseConfig


class ToBeVpnConfig(BaseConfig, env_prefix="TOBEVPN_"):
    # the old device service reads the same variable; 0 keeps the trial plan's own limit
    anonymous_trial_traffic_gb: int = Field(default=0, ge=0)

from typing import Literal

from pydantic import SecretStr

from .base import BaseConfig


class BackupS3Config(BaseConfig, env_prefix="BACKUP_S3_"):
    enabled: bool = False
    database: bool = True
    assets: bool = True
    endpoint: str = ""
    bucket: str = ""
    region: str = "us-east-1"
    prefix: str = "remnashop"
    addressing_style: Literal["path", "virtual", "auto"] = "path"
    access_key: SecretStr | None = None
    secret_key: SecretStr | None = None

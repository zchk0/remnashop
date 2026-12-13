from typing import Optional

from pydantic import RedisDsn, SecretStr

from .base import BaseConfig


class RedisConfig(BaseConfig, env_prefix="REDIS_"):
    host: str = "remnashop-redis"
    port: int = 6379
    name: str = "0"
    password: Optional[SecretStr] = None

    queue_dsn: Optional[SecretStr] = None

    @property
    def taskiq_dsn(self) -> str:
        return self.queue_dsn.get_secret_value() if self.queue_dsn else self.dsn

    @property
    def dsn(self) -> str:
        return RedisDsn.build(
            scheme="redis",
            password=self.password.get_secret_value() if self.password else None,
            host=self.host,
            port=self.port,
            path=self.name,
        ).unicode_string()

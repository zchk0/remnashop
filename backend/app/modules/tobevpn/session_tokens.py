from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Final, Optional

import orjson
from pydantic import SecretStr

from app.modules.tobevpn.dto import DeviceTokensDto, IssuedDeviceSessionDto, LinkedDeviceDto

ACCESS_LIFETIME: Final[timedelta] = timedelta(minutes=30)
REFRESH_LIFETIME: Final[timedelta] = timedelta(days=90)


def token_digest(token: str) -> str:
    # stored hashes cover the JSON string, including the surrounding quotes
    return sha256(orjson.dumps(token)).hexdigest()


def new_tokens() -> DeviceTokensDto:
    return DeviceTokensDto(
        access_token=SecretStr(token_urlsafe(32)), refresh_token=SecretStr(token_urlsafe(48))
    )


def issued_session(
    tokens: DeviceTokensDto, device: Optional[LinkedDeviceDto]
) -> IssuedDeviceSessionDto:
    return IssuedDeviceSessionDto(
        tokens=tokens,
        expires_in=int(ACCESS_LIFETIME.total_seconds()),
        refresh_expires_in=int(REFRESH_LIFETIME.total_seconds()),
        device=device,
    )

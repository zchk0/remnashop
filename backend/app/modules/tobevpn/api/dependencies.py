from hashlib import sha256
from typing import Annotated, Final

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import Depends, Header, Request, status
from redis.asyncio import Redis

from app.api.dependencies.rate_limit import enforce_rate_budget
from app.core.utils.http import ip_rate_bucket, resolve_client_ip
from app.modules.tobevpn.api.errors import DeviceError
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.usecases import AuthenticateDeviceUseCase

_RATE_BUCKET: Final[str] = "device"
_RATE_LIMIT: Final[int] = 300


async def limit_by_address(request: Request, redis: Redis) -> None:
    """The quota of a request no valid session stands behind."""
    identity = f"ip:{ip_rate_bucket(resolve_client_ip(request))}"
    await enforce_rate_budget(redis, _RATE_BUCKET, identity, _RATE_LIMIT)


async def _limit_by_device(device_id: str, redis: Redis) -> None:
    # the id is whatever the client once sent: hashed for the key and the log
    identity = f"id:{sha256(device_id.encode()).hexdigest()[:32]}"
    await enforce_rate_budget(redis, _RATE_BUCKET, identity, _RATE_LIMIT)


@inject
async def get_device_session(
    request: Request,
    redis: FromDishka[Redis],
    authenticate_device_use_case: FromDishka[AuthenticateDeviceUseCase],
    authorization: Annotated[str, Header()] = "",
) -> DeviceSessionDto:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        await limit_by_address(request, redis)
        raise DeviceError(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    session = await authenticate_device_use_case.execute(token)
    if session is None:
        await limit_by_address(request, redis)
        raise DeviceError(status.HTTP_401_UNAUTHORIZED, "Invalid or expired access token")
    await _limit_by_device(session.device_id, redis)
    return session


CurrentDevice = Annotated[DeviceSessionDto, Depends(get_device_session)]


def linked_telegram_id(session: DeviceSessionDto) -> int:
    if session.telegram_id is None:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a Telegram user"
        )
    return session.telegram_id

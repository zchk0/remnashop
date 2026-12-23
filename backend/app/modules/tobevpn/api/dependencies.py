from hashlib import sha256
from typing import Annotated, Final, Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import Depends, Header, Request, status
from redis.asyncio import Redis

from app.api.dependencies.rate_limit import enforce_rate_budget
from app.api.errors import ApiError
from app.core.utils.http import ip_rate_bucket, resolve_client_ip
from app.modules.tobevpn.api.errors import DeviceError
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.usecases import AuthenticateDeviceUseCase

_RATE_BUCKET: Final[str] = "device"
_RATE_LIMIT: Final[int] = 300
_AVATAR_RATE_BUCKET: Final[str] = "device-avatar"
_AVATAR_RATE_LIMIT: Final[int] = 20
_ACTIVATION_RATE_BUCKET: Final[str] = "device-promocode"
_ACTIVATION_RATE_LIMIT: Final[int] = 10


async def limit_by_address(request: Request, redis: Redis) -> None:
    """The quota of a request no valid session stands behind."""
    identity = f"ip:{ip_rate_bucket(resolve_client_ip(request))}"
    await enforce_rate_budget(redis, _RATE_BUCKET, identity, _RATE_LIMIT)


def _device_identity(device_id: str) -> str:
    # the id is whatever the client once sent: hashed for the key and the log
    return f"id:{sha256(device_id.encode()).hexdigest()[:32]}"


async def limit_avatar(session: DeviceSessionDto, redis: Redis) -> None:
    """On top of the device's own quota: a miss costs three calls to Telegram."""
    identity = _device_identity(session.device_id)
    try:
        await enforce_rate_budget(redis, _AVATAR_RATE_BUCKET, identity, _AVATAR_RATE_LIMIT)
    except ApiError as error:
        raise DeviceError(
            error.status_code,
            "Avatar request rate limit exceeded",
            headers=dict(error.headers or {}),
        ) from error


async def limit_activation(session: DeviceSessionDto, redis: Redis) -> None:
    """On top of the device's own quota: keeps codes from being guessed."""
    await enforce_rate_budget(
        redis, _ACTIVATION_RATE_BUCKET, _device_identity(session.device_id), _ACTIVATION_RATE_LIMIT
    )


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
    await enforce_rate_budget(redis, _RATE_BUCKET, _device_identity(session.device_id), _RATE_LIMIT)
    return session


CurrentDevice = Annotated[DeviceSessionDto, Depends(get_device_session)]


def linked_telegram_id(session: DeviceSessionDto) -> int:
    if session.telegram_id is None:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a Telegram user"
        )
    return session.telegram_id


def own_telegram_id(session: DeviceSessionDto, requested: Optional[int]) -> int:
    """The binding decides; an id from the request may only repeat it."""
    own_id = linked_telegram_id(session)
    if requested is not None and requested != own_id:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "telegram_id does not match current device session"
        )
    return own_id

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from typing import Annotated, Final, Optional

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import Depends, Header, Request, status
from redis.asyncio import Redis

from app.api.dependencies.rate_limit import enforce_rate_budget
from app.api.errors import ApiError
from app.core.constants import TTL_1D
from app.core.utils.http import ip_rate_bucket, resolve_client_ip
from app.core.utils.rate_counter import hit_counter, release_counter, user_rate_key
from app.modules.tobevpn.api.errors import DeviceError
from app.modules.tobevpn.dto import DeviceSessionDto
from app.modules.tobevpn.exceptions import ReferrerRefusedError
from app.modules.tobevpn.usecases import AuthenticateDeviceUseCase

_RATE_BUCKET: Final[str] = "device"
_RATE_LIMIT: Final[int] = 300
_AVATAR_RATE_BUCKET: Final[str] = "device-avatar"
_AVATAR_RATE_LIMIT: Final[int] = 20
_ACTIVATION_RATE_BUCKET: Final[str] = "device-promocode"
_ACTIVATION_RATE_LIMIT: Final[int] = 10
_TRIAL_RATE_BUCKET: Final[str] = "device-trial"
_TRIAL_RATE_LIMIT: Final[int] = 30
_LINK_RESET_RATE_BUCKET: Final[str] = "device-link-reset"
_LINK_RESET_RATE_LIMIT: Final[int] = 5
_SIGN_IN_RATE_LIMIT: Final[int] = 20
_REFERRER_RATE_BUCKET: Final[str] = "device-referrer"
_REFERRER_ERROR_LIMIT: Final[int] = 20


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


async def limit_sign_in(session: DeviceSessionDto, redis: Redis, step: str) -> None:
    """On top of the device's own quota: every call leaves a row or tries a code."""
    await enforce_rate_budget(
        redis, f"device-{step}", _device_identity(session.device_id), _SIGN_IN_RATE_LIMIT
    )


async def limit_link_reset(session: DeviceSessionDto, redis: Redis) -> None:
    """On top of the device's own quota: each reset disconnects every device of the account."""
    await enforce_rate_budget(
        redis, _LINK_RESET_RATE_BUCKET, _device_identity(session.device_id), _LINK_RESET_RATE_LIMIT
    )


async def limit_trial(request: Request, redis: Redis) -> None:
    """By address: device ids are free to make up, and each one may get a panel user."""
    identity = f"ip:{ip_rate_bucket(resolve_client_ip(request))}"
    await enforce_rate_budget(redis, _TRIAL_RATE_BUCKET, identity, _TRIAL_RATE_LIMIT)


@asynccontextmanager
async def limit_referrer_errors(telegram_id: int, redis: Redis) -> AsyncIterator[None]:
    """Counts refusals only: they would tell which Telegram ids are customers."""
    key = user_rate_key(_REFERRER_RATE_BUCKET, telegram_id)
    # taken before the check, so parallel guesses can't outrun the counter
    if await hit_counter(redis, key, TTL_1D) > _REFERRER_ERROR_LIMIT:
        await release_counter(redis, key)
        raise DeviceError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Referrer assignment error limit exceeded",
            headers={"Retry-After": str(max(1, await redis.ttl(key)))},
        )
    is_refused = False
    try:
        yield
    except ReferrerRefusedError:
        is_refused = True
        raise
    finally:
        if not is_refused:
            await release_counter(redis, key)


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


def check_own_device(session: DeviceSessionDto, requested: Optional[str]) -> None:
    if requested is not None and requested != session.device_id:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "device_id does not match current device session"
        )


def check_own_link(session: DeviceSessionDto, short_uuid: str) -> None:
    if session.short_uuid is None:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "Current device session is not linked to a subscription"
        )
    if short_uuid != session.short_uuid:
        raise DeviceError(
            status.HTTP_403_FORBIDDEN, "short_uuid does not match current device session"
        )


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

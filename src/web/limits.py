from collections.abc import AsyncIterator, Awaitable
from ipaddress import ip_network
from time import time
from typing import cast

import jwt
from fastapi import HTTPException, Request
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.core.config import AppConfig
from src.web.endpoints.public._common import decode_access_token

# Endpoint names are independent of URL parameters and API prefixes.
_ROUTE_LIMITS = {
    "register_public_user": 5,
    "refresh_access_token": 30,
    "logout": 30,
    "link_telegram_account": 10,
    "change_public_user_password": 5,
    "change_email": 5,
    "request_email_verification_code": 5,
    "confirm_email_verification": 10,
    "activate_promocode_web": 10,
    "activate_promocode_for_device": 10,
    "activate_trial_web": 5,
    "purchase_trial_web": 10,
    "purchase_subscription": 10,
    "extend_subscription": 10,
    "reissue_current_subscription": 5,
    "reset_panel_subscription": 5,
    "redeem_days": 10,
    "request_auth": 20,
    "tv_pair_create": 20,
    "tv_pair_confirm": 20,
    "ensure_user": 30,
}
_FAILURE_LIMITS = {"login_public_user": 10, "telegram_login": 20, "telegram_webapp_login": 20}

_RESERVE = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], 65) end
return count
"""
_RELEASE = """
if tonumber(redis.call('GET', KEYS[1]) or '0') > 0 then redis.call('DECR', KEYS[1]) end
"""


def _ip(request: Request) -> str:
    host = request.client.host if request.client else "unknown"
    if ":" in host:
        try:
            host = str(ip_network(f"{host}/64", strict=False))
        except ValueError:
            pass
    return f"ip:{host}"


def _identity(request: Request, config: AppConfig) -> str:
    token = request.cookies.get("access_token")
    if token and config.jwt_secret:
        try:
            uid = decode_access_token(token, config.jwt_secret.get_secret_value())
            return f"user:{uid}"
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
            pass
    return _ip(request)


async def api_quota(request: Request) -> AsyncIterator[None]:
    container = request.state.dishka_container
    redis: Redis = await container.get(Redis)
    name = request.scope["route"].name
    ip = _ip(request)
    identity = (
        _identity(request, await container.get(AppConfig))
        if name not in _FAILURE_LIMITS and name != "register_public_user"
        else ip
    )
    minute, offset = divmod(int(time()), 60)

    async def reserve(bucket: str, limit: int) -> str:
        key = f"remnashop:quota:{minute}:{bucket}"
        if await cast(Awaitable[int], redis.eval(_RESERVE, 1, key)) > limit:
            raise HTTPException(
                429, detail="Rate limit exceeded", headers={"Retry-After": str(60 - offset)}
            )
        return key

    if name == "payments_webhook":
        await reserve(f"payments:{ip}", 300)
    else:
        await reserve(f"global:{identity}", 300)
    if name in _ROUTE_LIMITS:
        await reserve(f"{name}:{identity}", _ROUTE_LIMITS[name])
    if name not in _FAILURE_LIMITS:
        yield
        return

    # Reserve before authentication to cover concurrent attempts. Successful sign-ins
    # behind a shared VPN exit must not consume the failed credential budget.
    key = await reserve(f"{name}:{ip}", _FAILURE_LIMITS[name])
    failed = False
    try:
        yield
    except StarletteHTTPException as exc:
        failed = exc.status_code == 401
        raise
    finally:
        if not failed:
            await cast(Awaitable[None], redis.eval(_RELEASE, 1, key))

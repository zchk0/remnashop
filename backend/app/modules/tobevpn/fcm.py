import asyncio
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final, Optional

import httpx
import jwt
from loguru import logger
from pydantic import ValidationError

from app.core.config import AppConfig
from app.core.utils.time import datetime_now
from app.modules.tobevpn.dto import DevicePushDto, FcmServiceAccountDto, PushResultDto

FCM_TIMEOUT_S: Final[int] = 8

_OAUTH_URL: Final[str] = "https://oauth2.googleapis.com/token"
_OAUTH_SCOPE: Final[str] = "https://www.googleapis.com/auth/firebase.messaging"
_ASSERTION_TTL_S: Final[int] = 3600
_TOKEN_MARGIN_S: Final[int] = 60
_MIN_RETRY_S: Final[int] = 60
_BODY_LENGTH: Final[int] = 180
# built into the released apps
_ANDROID_CHANNEL: Final[str] = "tobevpn_announcements"
_APP_ACTIONS: Final[frozenset[str]] = frozenset({"year_summary"})


class FcmClient:
    """Lives as long as the process, so the access token is asked for once an hour."""

    def __init__(self, http: httpx.AsyncClient, config: AppConfig) -> None:
        self._http = http
        self._account = _parse_account(config.tobevpn.fcm_service_account_json.get_secret_value())
        self._token: Optional[str] = None
        self._expires_at = 0.0
        self._retry_token_at = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def is_configured(self) -> bool:
        return self._account is not None

    async def send(self, push: DevicePushDto) -> PushResultDto:
        ttl = int((push.expires_at - datetime_now()).total_seconds())
        if self._account is None or ttl <= 0:
            return PushResultDto()
        bearer = await self._access_token(self._account)
        if bearer is None:
            return PushResultDto(retry_after=_MIN_RETRY_S)
        try:
            async with asyncio.timeout(FCM_TIMEOUT_S):
                response = await self._http.post(
                    f"https://fcm.googleapis.com/v1/projects/{self._account.project_id}/messages:send",
                    headers={"Authorization": f"Bearer {bearer}"},
                    json={"message": _message(push, ttl)},
                )
            if response.status_code == httpx.codes.OK:
                return PushResultDto(is_delivered=True)
            if response.status_code == httpx.codes.UNAUTHORIZED:
                if self._token == bearer:
                    self._token = None
                return PushResultDto(retry_after=_MIN_RETRY_S)
            if response.status_code == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
                return PushResultDto(retry_after=_retry_after(response.headers.get("Retry-After")))
            if response.status_code == httpx.codes.NOT_FOUND:
                return PushResultDto(is_unregistered=_is_unregistered(response.json()))
        except (httpx.HTTPError, TimeoutError, ValueError):
            return PushResultDto(retry_after=_MIN_RETRY_S)
        logger.warning(f"Firebase refused a push with status {response.status_code}")
        return PushResultDto()

    async def _access_token(self, account: FcmServiceAccountDto) -> Optional[str]:
        async with self._token_lock:
            now = time.monotonic()
            if self._token is not None and now < self._expires_at:
                return self._token
            if now < self._retry_token_at:
                return None
            try:
                async with asyncio.timeout(FCM_TIMEOUT_S):
                    self._token, expires_in = await self._exchange(account)
            except (httpx.HTTPError, TimeoutError, jwt.PyJWTError, KeyError, TypeError, ValueError):
                self._token = None
                self._retry_token_at = time.monotonic() + _MIN_RETRY_S
                logger.warning("Failed to authorize the Firebase sender")
                return None
            self._expires_at = time.monotonic() + max(0, expires_in - _TOKEN_MARGIN_S)
            return self._token

    async def _exchange(self, account: FcmServiceAccountDto) -> tuple[str, int]:
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": account.client_email,
                "scope": _OAUTH_SCOPE,
                "aud": _OAUTH_URL,
                "iat": now,
                "exp": now + _ASSERTION_TTL_S,
            },
            account.private_key.get_secret_value(),
            algorithm="RS256",
            headers={"kid": account.private_key_id} if account.private_key_id else None,
        )
        response = await self._http.post(
            _OAUTH_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        response.raise_for_status()
        data = response.json()
        token = data["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Empty Firebase access token")
        return token, int(data["expires_in"])


def _parse_account(value: str) -> Optional[FcmServiceAccountDto]:
    if not value.strip():
        return None
    try:
        return FcmServiceAccountDto.model_validate_json(value)
    except ValidationError:
        # only the pushes stop: the worker also issues paid subscriptions
        logger.error("TOBEVPN_FCM_SERVICE_ACCOUNT_JSON is invalid, app pushes are off")
        return None


def _message(push: DevicePushDto, ttl: int) -> dict[str, Any]:
    notification_id = str(push.notification_id)
    data = {"notification_id": notification_id}
    if push.action in _APP_ACTIONS:
        data["action"] = push.action
    return {
        "token": push.token.get_secret_value(),
        "notification": {"title": push.title, "body": push.body[:_BODY_LENGTH]},
        "data": data,
        "android": {
            "ttl": f"{ttl}s",
            # the tag makes a repeated push replace the first one on the screen
            "notification": {"channel_id": _ANDROID_CHANNEL, "tag": notification_id},
        },
    }


def _retry_after(header: Optional[str]) -> float:
    if header is None:
        return _MIN_RETRY_S
    if header.isdecimal():
        return max(_MIN_RETRY_S, int(header))
    try:
        until: datetime = parsedate_to_datetime(header)
        return max(_MIN_RETRY_S, (until - datetime_now()).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return _MIN_RETRY_S


def _is_unregistered(data: Any) -> bool:
    error = data.get("error") if isinstance(data, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    return isinstance(details, list) and any(
        isinstance(detail, dict) and detail.get("errorCode") == "UNREGISTERED" for detail in details
    )

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.utils import is_body_allowed_for_status_code
from starlette.exceptions import HTTPException

from src.core.exceptions import CooldownError, PermissionDeniedError

_STATUS_CODES = {
    400: "REQUEST_INVALID",
    401: "AUTH_REQUIRED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "REQUEST_INVALID",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}
_DETAILS = {
    "User is blocked": "USER_BLOCKED",
    "Invalid email or password": "INVALID_CREDENTIALS",
    "Invalid or expired token": "INVALID_TOKEN",
    "Email already exists": "EMAIL_ALREADY_EXISTS",
    "User with this email already exists": "EMAIL_ALREADY_EXISTS",
    "Registration is closed": "REGISTRATION_CLOSED",
    "Registration requires an invitation": "REGISTRATION_INVITE_ONLY",
    "Payments are disabled": "PAYMENTS_DISABLED",
    "Trial is not available": "TRIAL_NOT_AVAILABLE",
    "Plan not found": "PLAN_NOT_FOUND",
    "Subscription not found": "SUBSCRIPTION_NOT_FOUND",
}


def _response(
    status: int,
    code: str,
    detail: Any,
    headers: Mapping[str, str] | None = None,
    available_at: datetime | None = None,
) -> JSONResponse:
    body = {"code": code, "detail": detail}
    if available_at:
        body["available_at"] = available_at.isoformat()
    return JSONResponse(jsonable_encoder(body), status_code=status, headers=headers)


def install_errors(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> Response:
        status = error.status_code
        if not is_body_allowed_for_status_code(status):
            return Response(status_code=status, headers=error.headers)
        detail = error.detail
        code = _STATUS_CODES.get(status, "HTTP_ERROR")
        if isinstance(detail, dict) and isinstance(detail.get("code"), str):
            code = detail["code"]
        elif isinstance(detail, str):
            code = _DETAILS.get(detail, code)
        cooldown = error.__cause__
        if isinstance(cooldown, CooldownError):
            return _response(
                status, "COOLDOWN_ACTIVE", detail, error.headers, cooldown.available_at
            )
        return _response(status, code, detail, error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> Response:
        errors = [
            {k: item[k] for k in ("loc", "msg", "type") if k in item} for item in error.errors()
        ]
        return _response(422, "REQUEST_INVALID", errors)

    @app.exception_handler(PermissionDeniedError)
    async def forbidden(_: Request, error: PermissionDeniedError) -> Response:
        return _response(403, "PERMISSION_DENIED", "Permission denied")

    @app.exception_handler(CooldownError)
    async def cooldown(_: Request, error: CooldownError) -> Response:
        return _response(429, "COOLDOWN_ACTIVE", str(error), available_at=error.available_at)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, error: Exception) -> Response:
        return _response(500, "INTERNAL_ERROR", "Internal server error")

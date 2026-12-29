"""Wire format of the released apps, separate from the dashboard's errors."""

from collections.abc import Callable, Coroutine
from typing import Any, Final, Optional, TypedDict, Union

from fastapi import HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.errors import ApiError

_CODE_BY_STATUS: Final[dict[int, str]] = {
    status.HTTP_400_BAD_REQUEST: "REQUEST_INVALID",
    status.HTTP_401_UNAUTHORIZED: "AUTH_REQUIRED",
    status.HTTP_403_FORBIDDEN: "PERMISSION_DENIED",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_413_CONTENT_TOO_LARGE: "PAYLOAD_TOO_LARGE",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "REQUEST_INVALID",
    status.HTTP_429_TOO_MANY_REQUESTS: "RATE_LIMITED",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "INTERNAL_ERROR",
    status.HTTP_502_BAD_GATEWAY: "BAD_GATEWAY",
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
}
_VALIDATION_FIELDS: Final[tuple[str, ...]] = ("loc", "msg", "type")


class LocalizedDeviceErrorDetail(TypedDict):
    code: str
    message: str
    translations: dict[str, str]


class DeviceError(HTTPException):
    def __init__(
        self,
        status_code: int,
        detail: Union[str, dict[str, str], LocalizedDeviceErrorDetail],
        *,
        code: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        if status_code == status.HTTP_401_UNAUTHORIZED:
            headers = {"WWW-Authenticate": "Bearer", **(headers or {})}
        super().__init__(status_code, detail, headers)
        # an object detail names its own code, and the apps read either place
        if code is None and isinstance(detail, dict):
            code = detail.get("code")
        self.code = code or _CODE_BY_STATUS.get(status_code, "HTTP_ERROR")


def _error_body(error: StarletteHTTPException) -> dict[str, Any]:
    if isinstance(error, DeviceError):
        return {"code": error.code, "detail": error.detail}
    detail = error.detail
    # the shared rate limiter answers in the dashboard's words
    if isinstance(error, ApiError) and error.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        detail = "Rate limit exceeded"
    return {"code": _CODE_BY_STATUS.get(error.status_code, "HTTP_ERROR"), "detail": detail}


class DeviceRoute(APIRoute):
    # read by global_rate_limit before the token is checked: only stops a flood, since
    # many devices share a VPN exit address. The real quota is in get_device_session
    rate_budget: Final[tuple[str, int]] = ("device-guard", 3000)

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def handle_device_request(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                # the submitted value stays out of the answer
                detail = [
                    {field: item[field] for field in _VALIDATION_FIELDS if field in item}
                    for item in error.errors()
                ]
                return JSONResponse(
                    jsonable_encoder({"code": "REQUEST_INVALID", "detail": detail}),
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            except StarletteHTTPException as error:
                return JSONResponse(
                    _error_body(error), status_code=error.status_code, headers=error.headers
                )

        return handle_device_request

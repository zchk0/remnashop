import re
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from starlette.routing import Match

from app.modules.tobevpn.api.errors import DeviceRoute

_CONFIG: Final[Path] = Path(__file__).resolve().parents[4] / "deploy" / "shop.conf"
# the released apps call these paths, so none of them may move
_OPERATIONS: Final[tuple[str, ...]] = (
    "GET /api/auth/status",
    "POST /api/auth/request",
    "GET /api/config",
    "GET /api/device/notifications",
    "GET /api/device/notifications/1",
    "POST /api/device/notifications/1/read",
    "PUT /api/device/push-registration",
    "POST /api/device/bootstrap",
    "POST /api/device/ensure-user",
    "POST /api/device/logout",
    "POST /api/device/referrer",
    "POST /api/device/refresh",
    "POST /api/device/register",
    "POST /api/device/save-email",
    "POST /api/device/unlink",
    "GET /api/device/traffic",
    "GET /api/devices",
    "GET /api/panel/nodes",
    "GET /api/panel/sub/1/info",
    "POST /api/panel/sub/1/reset",
    "POST /api/panel/sub/1/revoke",
    "GET /api/panel/user-by-telegram/1",
    "GET /api/purchase/plans",
    "GET /api/referrals",
    "GET /api/subscription/current-plan",
    "POST /api/tv/pair/confirm",
    "POST /api/tv/pair/create",
    "GET /api/tv/pair/status",
    "GET /api/user/avatar",
    "GET /api/user/promocodes",
    "POST /api/user/promocodes/activate",
    "GET /api/user/stats/yearly",
)


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_every_operation_of_the_apps_is_served(api_app: FastAPI, operation: str) -> None:
    method, path = operation.split()
    scope = {"type": "http", "method": method, "path": path, "headers": []}
    route = next(r for r in api_app.routes if r.matches(scope)[0] == Match.FULL)
    assert isinstance(route, DeviceRoute)


def test_the_gateway_knows_only_the_api_and_the_bot() -> None:
    config = _CONFIG.read_text(encoding="utf-8")
    assert set(re.findall(r"http://([a-z0-9-]+):", config)) == {"api", "telegram"}
    assert "location / { proxy_pass $api; }" in config
    assert "location ^~ /internal/ { return 404; }" in config

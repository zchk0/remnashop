from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from app.core.dto import ResponseModel
from app.modules.auth.bootstrap_request import BootstrapRequest

__all__ = [
    "BootstrapRequest",
    "LoginRequest",
    "RefreshResponse",
    "SessionListResponse",
    "SessionResponse",
    "StatusResponse",
]


class LoginRequest(BaseModel):
    login: str
    password: str


class StatusResponse(ResponseModel):
    is_login_allowed: bool
    is_register_allowed: bool
    oauth_providers: dict[str, bool]
    oidc_display_name: Optional[str] = None
    is_password_login_enabled: bool
    is_passkey_login_enabled: bool


class RefreshResponse(ResponseModel):
    access_token: str
    expires_in: int


class SessionResponse(ResponseModel):
    id: int
    ip_address: str
    user_agent: Optional[str] = None
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime


class SessionListResponse(ResponseModel):
    items: list[SessionResponse]
    total: int

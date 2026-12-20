"""Private adapter called by the authenticated upstream /start handler."""

import os
import secrets
from datetime import datetime, timezone
from types import SimpleNamespace

from aiogram.filters import CommandObject
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from src.application.common import Remnawave, TranslatorHub
from src.application.common.dao import UserDao
from src.application.common.dao.device import AuthTokenDao, DeviceSessionDao, LinkedDeviceDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.subscription.commands.purchase import ActivateTrialSubscription
from src.application.use_cases.user.queries.plans import GetAvailableTrial
from src.core.config import AppConfig
from src.telegram.routers.extra.device_auth import _is_auth_token, on_device_auth

router = APIRouter()


class Start(BaseModel):
    telegram_id: int = Field(gt=0)
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")


def require_telegram(authorization: str = Header("")) -> None:
    key = os.environ.get("PILOT_DEVICE_KEY")
    if not key or not secrets.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(403)


@router.post("/internal/device-start")
async def start(payload: Start, request: Request, authorization: str = Header("")) -> dict:
    require_telegram(authorization)
    scope = request.state.dishka_container
    auth = await scope.get(AuthTokenDao)
    if not _is_auth_token(payload.token):
        return {}
    record = await auth.get_by_token(payload.token)
    if record is None or record.status != "pending" or record.created_at is None:
        return {}
    config = await scope.get(AppConfig)
    if (
        datetime.now(timezone.utc) - record.created_at
    ).total_seconds() >= config.tobevpn.auth_request_ttl_seconds:
        return {}
    sessions = await scope.get(DeviceSessionDao)
    session = await sessions.get_by_device_id(record.device_id)
    if (
        not session
        or session.revoked_at
        or session.session_id != record.device_session_id
        or session.refresh_expires_at <= datetime.now(timezone.utc)
    ):
        return {}
    user = await (await scope.get(UserDao)).get_by_telegram_id(payload.telegram_id)
    if not user or user.is_blocked:
        return {}
    replies = []

    async def answer(text: str) -> None:
        replies.append(text)

    message = SimpleNamespace(from_user=SimpleNamespace(id=payload.telegram_id), answer=answer)
    hub = await scope.get(TranslatorHub)
    # The HTTP scope supplies dependencies explicitly, without aiogram middleware.
    handler = on_device_auth.__dishka_orig_func__
    await handler(
        message,
        CommandObject(command="start", args=payload.token),
        user,
        auth,
        await scope.get(LinkedDeviceDao),
        sessions,
        await scope.get(GetAvailableTrial),
        await scope.get(ActivateTrialSubscription),
        await scope.get(Remnawave),
        await scope.get(UnitOfWork),
        hub.get_translator_by_locale(locale=user.language),
    )
    return {"text": replies[-1]} if replies else {}

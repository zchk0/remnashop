"""
ToBeVPN device management, auth-token flow, TV pairing, and panel proxy endpoints.

These endpoints are consumed by the Android/TV client apps and keep
sensitive credentials (Remnawave API token) server-side.
"""

import hashlib
import html
import secrets
from collections.abc import Awaitable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Annotated, NoReturn, Optional, cast
from uuid import UUID

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from cachetools import TTLCache
from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from loguru import logger
from pydantic import UUID4, BaseModel, EmailStr, Field
from redis.asyncio import Redis
from remnapy.exceptions import ConflictError, NotFoundError
from remnapy.models import CreateUserRequestDto

from src.application.common import BotService, Cryptographer, Notifier, Remnawave
from src.application.common.dao import (
    AuthTokenDao,
    DeviceSessionDao,
    LinkedDeviceDao,
    PaymentGatewayDao,
    PlanDao,
    PromocodeDao,
    ReferralDao,
    SettingsDao,
    SubscriptionDao,
    TvPairingDao,
    UserDao,
)
from src.application.common.dao.user_statistics import UserStatisticsDao
from src.application.common.uow import UnitOfWork
from src.application.dto import (
    MessagePayloadDto,
    PaymentGatewayDto,
    PlanDto,
    PlanDurationDto,
    RemnaSubscriptionDto,
    SubscriptionDto,
    UserDto,
)
from src.application.dto.device import (
    AuthTokenDto,
    DeviceSessionDto,
    LinkedDeviceDto,
    TvPairingCodeDto,
)
from src.application.dto.settings import ExtraSettingsDto
from src.application.services import PricingService
from src.application.services.checkout import checkout_options
from src.application.services.device_binding import bind_linked_device
from src.application.services.traffic import (
    get_panel_traffic_reset_at,
    get_subscription_traffic_reset_at,
)
from src.application.services.traffic_ranking import LifetimeTrafficRanking
from src.application.services.yearly_rewards import YearlyRewardService
from src.application.use_cases.plan.queries.match import MatchPlan, MatchPlanDto
from src.application.use_cases.promocode.commands.activate import (
    ActivatePromocode,
    ActivatePromocodeDto,
)
from src.application.use_cases.referral.commands.attachment import (
    AttachReferral,
    AttachReferralDto,
)
from src.application.use_cases.user.queries.plans import GetAvailablePlans
from src.core.config import AppConfig
from src.core.constants import TIME_1D, TIME_1M, TTL_5M, TV_PAIRING_TTL_SECONDS
from src.core.enums import Deeplink, PlanAvailability, PurchaseType
from src.core.exceptions import PromocodeError, PromocodeIdempotencyConflictError
from src.core.types import RemnaDeviceDto, RemnaUserDto
from src.core.utils.converters import days_to_datetime, gb_to_bytes
from src.core.utils.device_description import (
    append_device_id_to_description,
    append_saved_anon_traffic_to_description,
)
from src.core.utils.panel_identity import (
    device_user_ref,
    matches_panel_user,
    panel_user_ref,
    remote_user_ref,
)
from src.infrastructure.remnawave_v3.compat import PanelClient
from src.web.schemas import (
    ToBeVpnReferralDataResponse,
    ToBeVpnReferralListItemResponse,
    ToBeVpnReferralsResponse,
    ToBeVpnReferralUserResponse,
)
from src.web.schemas.user_statistics import (
    ToBeVpnUserYearlyStatsData,
    ToBeVpnUserYearlyStatsResponse,
    ToBeVpnYearlyReward,
)


@dataclass(kw_only=True)
class DeviceAuthContext:
    device_id: Optional[str] = None
    telegram_id: Optional[int] = None
    panel_user_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None
    short_uuid: Optional[str] = None
    platform: Optional[str] = None
    session_id: Optional[UUID] = None
    verified_telegram_id: Optional[int] = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _extract_bearer_token(authorization: str) -> Optional[str]:
    auth_scheme, _, token = authorization.partition(" ")
    if auth_scheme.lower() != "bearer" or not token:
        return None
    return token


def _build_device_auth_unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _is_expired(expires_at: datetime) -> bool:
    return expires_at <= _utcnow()


def _build_session_response(
    access_token: str,
    refresh_token: str,
    access_expires_at: datetime,
    refresh_expires_at: datetime,
    linked_device: Optional[LinkedDeviceDto] = None,
) -> dict:
    now = _utcnow()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "Bearer",
        "expires_in": max(0, int((access_expires_at - now).total_seconds())),
        "refresh_expires_in": max(0, int((refresh_expires_at - now).total_seconds())),
        "device_id": linked_device.device_id if linked_device else None,
        "telegram_id": linked_device.telegram_id if linked_device else None,
        "panel_user_uuid": linked_device.panel_user_uuid if linked_device else None,
        "panel_user_id": linked_device.panel_user_id if linked_device else None,
        "short_uuid": linked_device.short_uuid if linked_device else None,
        "is_linked": bool(
            linked_device
            and (
                linked_device.telegram_id is not None
                or linked_device.panel_user_uuid
                or linked_device.panel_user_id
            )
        ),
    }


def _generate_session_tokens(
    device_id: str,
    platform: Optional[str],
    integrity_token: Optional[str],
    config: AppConfig,
    cryptographer: Cryptographer,
    current_session: Optional[DeviceSessionDto] = None,
) -> tuple[DeviceSessionDto, str, str]:
    now = _utcnow()
    access_token = secrets.token_urlsafe(32)
    refresh_token = secrets.token_urlsafe(48)
    session = DeviceSessionDto(
        device_id=device_id,
        access_token_hash=cryptographer.get_hash(access_token),
        refresh_token_hash=cryptographer.get_hash(refresh_token),
        access_expires_at=now + timedelta(seconds=config.tobevpn.access_token_ttl_seconds),
        refresh_expires_at=now + timedelta(seconds=config.tobevpn.refresh_token_ttl_seconds),
        platform=platform or (current_session.platform if current_session else None),
        integrity_token_hash=(
            cryptographer.get_hash(integrity_token)
            if integrity_token
            else (current_session.integrity_token_hash if current_session else None)
        ),
        last_used_at=now,
        revoked_at=None,
    )
    return session, access_token, refresh_token


def _merge_linked_device(
    device: LinkedDeviceDto,
    *,
    device_name: Optional[str] = None,
    device_type: Optional[str] = None,
    platform: Optional[str] = None,
) -> LinkedDeviceDto:
    return replace(
        device,
        device_name=device_name if device_name is not None else device.device_name,
        device_type=device_type if device_type is not None else device.device_type,
        platform=platform if platform is not None else device.platform,
    )


def _resolve_device_id(auth: DeviceAuthContext, device_id: Optional[str]) -> str:
    if auth.device_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Current device session is missing device identity",
        )

    if device_id is not None and device_id != auth.device_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="device_id does not match current device session",
        )

    return auth.device_id


def _resolve_unlink_device_id(auth: DeviceAuthContext, device_id: Optional[str]) -> str:
    if auth.device_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Current device session is missing device identity",
        )

    if device_id is not None:
        return device_id

    return auth.device_id


def _resolve_telegram_id(auth: DeviceAuthContext, telegram_id: Optional[int]) -> int:
    if auth.telegram_id is not None:
        if telegram_id is not None and telegram_id != auth.telegram_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="telegram_id does not match current device session",
            )
        return auth.telegram_id

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Current device session is not linked to a Telegram user",
    )


@inject
async def get_device_auth_context(
    config: FromDishka[AppConfig],
    cryptographer: FromDishka[Cryptographer],
    session_dao: FromDishka[DeviceSessionDao],
    device_dao: FromDishka[LinkedDeviceDao],
    authorization: Annotated[str, Header(alias="Authorization")] = "",
) -> DeviceAuthContext:
    if not config.tobevpn.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="ToBeVPN integration is not configured",
        )

    token = _extract_bearer_token(authorization)
    if not token:
        raise _build_device_auth_unauthorized("Missing bearer token")

    token_hash = cryptographer.get_hash(token)
    session = await session_dao.get_by_access_token_hash(token_hash)
    if not session or session.revoked_at or _is_expired(session.access_expires_at):
        logger.warning("Invalid or expired ToBeVPN device access token provided")
        raise _build_device_auth_unauthorized("Invalid or expired access token")

    linked_device = await device_dao.get_by_device_id(session.device_id)
    return DeviceAuthContext(
        device_id=session.device_id,
        telegram_id=linked_device.telegram_id if linked_device else None,
        panel_user_uuid=linked_device.panel_user_uuid if linked_device else None,
        panel_user_id=linked_device.panel_user_id if linked_device else None,
        short_uuid=linked_device.short_uuid if linked_device else None,
        platform=session.platform,
        session_id=session.session_id,
        verified_telegram_id=session.verified_telegram_id,
    )


router = APIRouter(prefix="/api")


_AVATAR_CACHE_MAX_BYTES = 64 * 1024 * 1024
_AVATAR_CACHE_CONTROL = f"private, max-age={TTL_5M}"
_AVATAR_RATE_LIMIT = 20
_AVATAR_RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
local ttl = redis.call('TTL', KEYS[1])
return {count, ttl}
"""
_avatar_cache: TTLCache[int, bytes] = TTLCache(
    maxsize=_AVATAR_CACHE_MAX_BYTES,
    ttl=TTL_5M,
    getsizeof=len,
)


async def _enforce_avatar_rate_limit(redis: Redis, device_id: str) -> None:
    key = f"rate_limit:tobevpn:avatar:{device_id}"
    result = cast(
        Awaitable[list[int]],
        redis.eval(
            _AVATAR_RATE_LIMIT_SCRIPT,
            1,
            key,
            TIME_1M,
        ),
    )
    count, ttl = await result
    if int(count) <= _AVATAR_RATE_LIMIT:
        return

    retry_after = max(1, int(ttl))
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Avatar request rate limit exceeded",
        headers={"Retry-After": str(retry_after)},
    )


ANONYMOUS_TRIAL_PRIORITY: dict[PlanAvailability, int] = {
    PlanAvailability.NEW: 2,
    PlanAvailability.ALL: 1,
}


def _get_plan_duration_days(plan: PlanDto) -> Optional[int]:
    if not plan.durations:
        return None

    duration = sorted(plan.durations, key=lambda d: d.order_index)[0]
    return duration.days


def _get_anonymous_trial_traffic_limit_bytes(config: AppConfig, plan: PlanDto) -> int:
    if config.tobevpn.anonymous_trial_traffic_gb > 0:
        return gb_to_bytes(config.tobevpn.anonymous_trial_traffic_gb)
    return gb_to_bytes(plan.traffic_limit)


def _get_effective_anonymous_trial_traffic_limit_bytes(
    traffic_limit_bytes: int,
    saved_anon_traffic: int,
) -> int:
    if traffic_limit_bytes <= 0:
        return 0

    return max(traffic_limit_bytes - saved_anon_traffic, 1)


async def _get_anonymous_trial_plan(plan_dao: PlanDao) -> Optional[PlanDto]:
    active_trials = await plan_dao.get_active_trial_plans()

    eligible_plans = [
        (ANONYMOUS_TRIAL_PRIORITY[plan.availability], plan.order_index, plan)
        for plan in active_trials
        if plan.availability in ANONYMOUS_TRIAL_PRIORITY and plan.durations
    ]

    if not eligible_plans:
        logger.info("No active trial plan available for ToBeVPN anonymous user")
        return None

    eligible_plans.sort(key=lambda item: (-item[0], item[1]))
    plan = eligible_plans[0][2]
    logger.info(f"Selected ToBeVPN trial plan '{plan.id}' with availability '{plan.availability}'")
    return plan


def _build_trial_config_data(config: AppConfig, plan: PlanDto) -> dict:
    duration_days = _get_plan_duration_days(plan)
    internal_squad_uuids = [str(uuid) for uuid in plan.internal_squads]

    return {
        "trial_plan_id": plan.id,
        "trial_plan_name": plan.name,
        "free_squad_uuid": internal_squad_uuids[0] if internal_squad_uuids else None,
        "free_squad_uuids": internal_squad_uuids,
        "external_squad_uuid": str(plan.external_squad) if plan.external_squad else None,
        "free_trial_traffic_bytes": _get_anonymous_trial_traffic_limit_bytes(config, plan),
        "free_trial_days": duration_days,
    }


def _build_device_username(device_id: str) -> str:
    digest = hashlib.sha256(device_id.encode()).hexdigest()[:32]
    return f"app_{digest}"


def _build_anonymous_description(
    plan: PlanDto,
    device_id: str,
    saved_anon_traffic: int = 0,
) -> str:
    description = plan.description or f"ToBeVPN trial: {plan.name}"
    description = append_device_id_to_description(description, device_id)
    return append_saved_anon_traffic_to_description(description, saved_anon_traffic)


async def _ensure_panel_user_device_comment(
    remnawave_sdk: PanelClient,
    user: RemnaUserDto,
    device_id: str,
    saved_anon_traffic: int = 0,
) -> None:
    description = append_device_id_to_description(user.description, device_id)
    description = append_saved_anon_traffic_to_description(description, saved_anon_traffic)
    if description == (user.description or "").strip():
        return

    await remnawave_sdk.users.update_user_fields(remote_user_ref(user), description=description)


def _get_plan_purchase_type(
    plan: PlanDto,
    current_subscription: Optional[SubscriptionDto],
    renewable_plan_id: Optional[int],
) -> PurchaseType:
    if not current_subscription:
        return PurchaseType.NEW

    if renewable_plan_id == plan.id:
        return PurchaseType.RENEW

    return PurchaseType.CHANGE


async def _build_duration_data(
    plan: PlanDto,
    duration: PlanDurationDto,
    user: UserDto,
    gateways: list[PaymentGatewayDto],
    pricing_service: PricingService,
    bot_service: BotService,
    checkout: ExtraSettingsDto | None = None,
) -> dict:
    plan_id = plan.id
    if plan_id is None:
        raise ValueError("Plan id is required to build ToBeVPN purchase link")

    duration = pricing_service.projected(plan).get_duration(duration.days) or duration
    prices_by_currency = {price.currency: price for price in duration.prices}
    list_discounts = {
        price.currency: pricing_service.get_duration_discount(plan, duration, price.currency)
        for price in duration.prices
    }
    payment_methods = []
    checkout = checkout or ExtraSettingsDto()
    bot_start_param = f"{Deeplink.BUY.with_underscore}{plan_id}_{duration.days}"

    for gateway in gateways:
        price = prices_by_currency.get(gateway.currency)
        if price is None or not gateway.available_in("telegram"):
            continue

        pricing = pricing_service.calculate_for_duration(
            user, duration, gateway.currency, apply_discount=not plan.is_trial
        )
        options = checkout_options(gateway, pricing, checkout, pricing_service)
        if not options:
            continue
        default = next((option for option in options if option.method.id is None), options[0])
        discount_percent = max(
            pricing.discount_percent,
            pricing_service.get_duration_discount(
                plan,
                duration,
                gateway.currency,
                applied_discount_percent=pricing.discount_percent,
            ),
        )
        payment_methods.append(
            {
                "gateway_type": gateway.type.value,
                "currency": gateway.currency.value,
                "original_amount": str(pricing.original_amount),
                "final_amount": str(default.pricing.final_amount),
                "discount_percent": discount_percent,
                "plan_discount_percent": pricing.plan_discount_percent,
                "credit_days": pricing.credit_days,
                "change_credit": str(pricing.change_credit),
                "is_recommended": any(option.recommended for option in options),
                "options": [
                    {
                        "payment_method": option.method.id,
                        "title": option.method.title,
                        "is_recommended": option.recommended,
                        "final_amount": str(option.pricing.final_amount),
                        "plan_amount": str(option.pricing.amount_for_plan),
                        "markup_amount": str(option.pricing.method_markup_amount),
                        "markup_percent": str(option.pricing.method_markup_percent),
                    }
                    for option in options
                ],
            }
        )

    payment_methods.sort(key=lambda method: not method["is_recommended"])
    return {
        "id": duration.id,
        "days": duration.days,
        "order_index": duration.order_index,
        "bot_start_param": bot_start_param,
        "bot_payment_url": await bot_service.get_purchase_url(plan_id, duration.days),
        "prices": [
            {
                "currency": price.currency.value,
                "amount": str(price.price),
                "discount_percent": list_discounts[price.currency],
            }
            for price in duration.prices
        ],
        "payment_methods": payment_methods,
    }


async def _build_purchase_plan_data(
    plan: PlanDto,
    user: UserDto,
    current_subscription: Optional[SubscriptionDto],
    renewable_plan_id: Optional[int],
    gateways: list[PaymentGatewayDto],
    pricing_service: PricingService,
    bot_service: BotService,
    checkout: ExtraSettingsDto | None = None,
) -> dict:
    purchase_type = _get_plan_purchase_type(plan, current_subscription, renewable_plan_id)
    pricing_service = await pricing_service.prepare(user, plan, purchase_type)

    return {
        "id": plan.id,
        "public_code": plan.public_code,
        "name": plan.name,
        "description": plan.description,
        "type": plan.type.value,
        "availability": plan.availability.value,
        "purchase_type": purchase_type.value,
        "traffic_limit": plan.traffic_limit,
        "traffic_limit_strategy": plan.traffic_limit_strategy.value,
        "device_limit": plan.device_limit,
        "tag": plan.tag,
        "order_index": plan.order_index,
        "internal_squad_uuids": [str(squad_uuid) for squad_uuid in plan.internal_squads],
        "external_squad_uuid": str(plan.external_squad) if plan.external_squad else None,
        "durations": [
            await _build_duration_data(
                plan=plan,
                duration=duration,
                user=user,
                gateways=gateways,
                pricing_service=pricing_service,
                bot_service=bot_service,
                checkout=checkout,
            )
            for duration in sorted(plan.durations, key=lambda item: item.order_index)
        ],
    }


def _datetime_to_iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _datetime_to_timestamp(value: Optional[datetime]) -> Optional[int]:
    return int(value.timestamp()) if value else None


def _build_promocode_plan_snapshot(
    plan_snapshot: Optional[dict[str, object]],
) -> Optional[dict[str, object]]:
    if plan_snapshot is None:
        return None

    return {
        "name": plan_snapshot.get("name"),
        "duration": plan_snapshot.get("duration"),
    }


def _build_promocode_http_error(
    status_code: int,
    code: str,
    message: str,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
    )


def _build_current_plan_data(
    subscription: SubscriptionDto,
    *,
    traffic_reset_at: Optional[datetime] = None,
) -> dict:
    plan = subscription.plan_snapshot

    return {
        "current_plan": {
            "id": plan.id,
            "name": plan.name,
            "type": plan.type.value,
            "tag": plan.tag,
            "is_trial": plan.is_trial,
            "duration_days": plan.duration,
            "traffic_limit": plan.traffic_limit,
            "traffic_limit_bytes": gb_to_bytes(plan.traffic_limit),
            "traffic_limit_strategy": plan.traffic_limit_strategy.value,
            "device_limit": plan.device_limit,
            "internal_squad_uuids": [str(squad_uuid) for squad_uuid in plan.internal_squads],
            "external_squad_uuid": str(plan.external_squad) if plan.external_squad else None,
        },
        "subscription": {
            "id": subscription.id,
            "user_remna_id": str(subscription.user_remna_id)
            if subscription.user_remna_id
            else None,
            "panel_user_id": subscription.panel_user_id,
            "status": subscription.current_status.value,
            "stored_status": subscription.status.value,
            "is_active": subscription.is_active,
            "is_expired": subscription.is_expired,
            "is_unlimited": subscription.is_unlimited,
            "is_trial": subscription.is_trial,
            "traffic_limit": subscription.traffic_limit,
            "traffic_limit_bytes": gb_to_bytes(subscription.traffic_limit),
            "traffic_limit_strategy": subscription.traffic_limit_strategy.value,
            "next_traffic_reset_at": _datetime_to_iso(traffic_reset_at),
            "next_traffic_reset_at_ts": _datetime_to_timestamp(traffic_reset_at),
            "device_limit": subscription.device_limit,
            "expire_at": _datetime_to_iso(subscription.expire_at),
            "expire_at_ts": _datetime_to_timestamp(subscription.expire_at),
            "created_at": _datetime_to_iso(subscription.created_at),
            "created_at_ts": _datetime_to_timestamp(subscription.created_at),
            "updated_at": _datetime_to_iso(subscription.updated_at),
            "updated_at_ts": _datetime_to_timestamp(subscription.updated_at),
            "url": subscription.url,
        },
    }


async def _get_panel_user_by_telegram_id(
    telegram_id: int,
    remnawave: Remnawave,
) -> Optional[RemnaUserDto]:
    try:
        panel_users = await remnawave.get_users_by_telegram_id(telegram_id)
    except Exception as e:
        logger.warning(
            f"Could not read panel user for telegram '{telegram_id}': {type(e).__name__}: {e}"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remnawave panel is temporarily unavailable",
            headers={"Retry-After": "5"},
        ) from e
    return panel_users[0] if panel_users else None


async def _get_anonymous_panel_user_by_device_id(
    device_id: str,
    remnawave_sdk: PanelClient,
) -> Optional[RemnaUserDto]:
    try:
        return await remnawave_sdk.users.get_user_by_username(_build_device_username(device_id))
    except NotFoundError:
        return None


def _get_saved_anon_traffic(device: Optional[LinkedDeviceDto]) -> int:
    return int(device.anon_traffic_bytes or 0) if device else 0


def _is_linked_device_bound(device: Optional[LinkedDeviceDto]) -> bool:
    return bool(
        device
        and (device.telegram_id is not None or device.panel_user_uuid or device.panel_user_id)
    )


def _build_panel_user_data(
    user: RemnaUserDto,
    *,
    extra_traffic_used_bytes: int = 0,
    anon_traffic_bytes: int = 0,
    traffic_limit_bytes: Optional[int] = None,
    trial_plan_id: Optional[int] = None,
    is_anonymous: bool = False,
) -> dict:
    anon_traffic_bytes = anon_traffic_bytes or extra_traffic_used_bytes
    data = {
        "short_uuid": str(user.short_uuid),
        "panel_user_uuid": str(user.uuid) if user.uuid else None,
        "panel_user_id": getattr(user, "id", None),
        "traffic_limit_bytes": traffic_limit_bytes
        if traffic_limit_bytes is not None
        else user.traffic_limit_bytes or 0,
        "traffic_used_bytes": int(user.used_traffic_bytes or 0) + extra_traffic_used_bytes,
        "anon_traffic_bytes": anon_traffic_bytes,
        "max_devices": user.hwid_device_limit or 0,
        "is_anonymous": is_anonymous,
        "telegram_id": user.telegram_id,
    }

    if trial_plan_id is not None:
        data["trial_plan_id"] = trial_plan_id

    return data


def _build_hwid_device_data(device: RemnaDeviceDto, name: str | None = None) -> dict:
    return {
        "device_id": device.hwid,
        "hwid": device.hwid,
        "device_name": name or device.device_model,
        "name": name,
        "device_type": "hwid",
        "platform": device.platform,
        "device_model": device.device_model,
        "user_agent": device.user_agent,
        "linked_at": None,
        "last_seen_at": None,
        "created_at": getattr(device, "created_at", None),
        "last_fetched_at": getattr(device, "updated_at", None),
    }


async def _get_panel_device_ids(
    panel_user: RemnaUserDto,
    remnawave: Remnawave,
) -> Optional[list[str]]:
    """HWIDs the panel currently knows for this account.

    Returns None when the panel cannot be reached, so the caller falls back to
    the local table instead of wrongly treating the account as empty.
    """
    try:
        devices = await remnawave.get_devices(remote_user_ref(panel_user))
    except Exception as e:
        logger.warning(f"Could not read panel devices for '{panel_user.uuid}': {e}")
        return None
    return [device.hwid for device in devices if device.hwid]


def _get_device_limit(panel_user: RemnaUserDto) -> int:
    return panel_user.hwid_device_limit or 0


def _ensure_subscription_short_uuid_access(auth: DeviceAuthContext, short_uuid: str) -> None:
    if auth.short_uuid is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Current device session is not linked to a subscription",
        )

    if short_uuid != auth.short_uuid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="short_uuid does not match current device session",
        )


async def _get_panel_user_by_subscription_short_uuid(
    short_uuid: str,
    remnawave_sdk: PanelClient,
) -> Optional[RemnaUserDto]:
    try:
        return await remnawave_sdk.users.get_user_by_short_uuid(short_uuid)
    except NotFoundError:
        return None


async def _get_panel_user_for_subscription_action(
    auth: DeviceAuthContext,
    short_uuid: str,
    remnawave: Remnawave,
    remnawave_sdk: PanelClient,
) -> Optional[RemnaUserDto]:
    _ensure_subscription_short_uuid_access(auth, short_uuid)

    if auth.panel_user_id is not None or auth.panel_user_uuid:
        try:
            panel_user = await remnawave.get_user_by_uuid(
                panel_user_ref(auth.panel_user_uuid, auth.panel_user_id)
            )
        except ValueError:
            logger.warning(f"Invalid panel_user_uuid in device session: '{auth.panel_user_uuid}'")
            return None

        if panel_user and str(panel_user.short_uuid) != short_uuid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="short_uuid does not match current device session",
            )

        return panel_user

    return await _get_panel_user_by_subscription_short_uuid(short_uuid, remnawave_sdk)


def _get_panel_user_telegram_id(panel_user: RemnaUserDto) -> Optional[int]:
    if panel_user.telegram_id is None:
        return None

    try:
        return int(panel_user.telegram_id)
    except (TypeError, ValueError):
        logger.warning(
            f"Invalid telegram_id '{panel_user.telegram_id}' for RemnaUser '{panel_user.uuid}'"
        )
        return None


async def _sync_subscription_from_panel_user(
    panel_user: RemnaUserDto,
    user_dao: UserDao,
    subscription_dao: SubscriptionDao,
    remnawave: Remnawave,
) -> tuple[Optional[SubscriptionDto], bool]:
    telegram_id = _get_panel_user_telegram_id(panel_user)
    if telegram_id is None:
        return None, False

    user = await user_dao.get_by_telegram_id(telegram_id)
    if user is None:
        logger.warning(f"Local user for telegram '{telegram_id}' not found during sync")
        return None, False

    subscription = await subscription_dao.get_current(user.id)
    if subscription is None:
        logger.warning(
            f"Current local subscription for telegram '{telegram_id}' not found during sync"
        )
        return None, False

    remna_subscription = RemnaSubscriptionDto.from_remna_user(panel_user)
    synced_subscription = remnawave.apply_sync(subscription, remna_subscription)
    changed = bool(synced_subscription.changed_data)
    updated_subscription = await subscription_dao.update(synced_subscription)
    return updated_subscription, changed


async def _sync_linked_devices_subscription_identity(
    panel_user: RemnaUserDto,
    device_dao: LinkedDeviceDao,
) -> int:
    telegram_id = _get_panel_user_telegram_id(panel_user)
    if telegram_id is None:
        return 0

    devices = await device_dao.get_by_telegram_id(telegram_id)
    panel_user_uuid = str(panel_user.uuid) if panel_user.uuid else None
    short_uuid = str(panel_user.short_uuid)

    updated_count = 0
    for device in devices:
        if device.panel_user_id == panel_user.id and device.short_uuid == short_uuid:
            continue

        await device_dao.upsert(
            replace(
                device,
                panel_user_uuid=panel_user_uuid,
                panel_user_id=panel_user.id,
                short_uuid=short_uuid,
            )
        )
        updated_count += 1

    return updated_count


# ── Config endpoint ────────────────────────────────────────────
@router.get("/config")
@inject
async def get_config(
    config: FromDishka[AppConfig],
    plan_dao: FromDishka[PlanDao],
) -> dict:
    trial_plan = await _get_anonymous_trial_plan(plan_dao)
    if not trial_plan:
        return {"success": False, "message": "Trial plan is not configured", "data": None}

    return {
        "success": True,
        "data": _build_trial_config_data(config, trial_plan),
    }


# ── Request / response models ────────────────────────────────────
class AuthRequest(BaseModel):
    device_id: Optional[str] = None
    auth_token: Optional[str] = None
    panel_user_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None


class DeviceBootstrapRequest(BaseModel):
    device_id: str
    platform: Optional[str] = None
    integrity_token: Optional[str] = None


class DeviceRefreshRequest(BaseModel):
    refresh_token: str


class DeviceRegisterRequest(BaseModel):
    device_id: Optional[str] = None
    telegram_id: Optional[int] = None
    device_name: Optional[str] = None
    device_type: Optional[str] = None
    platform: Optional[str] = None


class SetReferrerRequest(BaseModel):
    referrer_id: int = Field(gt=0, description="Telegram ID of the referrer")


class DeviceUnlinkRequest(BaseModel):
    device_id: Optional[str] = None
    telegram_id: Optional[int] = None
    reset_subscription: bool = Field(
        default=True,
        description="Reissue the subscription link when unlinking another device. "
        "Set to false to keep the current link.",
    )


class TvPairCreateRequest(BaseModel):
    device_id: Optional[str] = None


class TvPairConfirmRequest(BaseModel):
    code: str
    telegram_id: Optional[int] = None


class PromocodeActivateRequest(BaseModel):
    code: str
    request_id: UUID4


# ── Auth token endpoints ─────────────────────────────────────────
@router.post("/auth/request")
@inject
async def request_auth(
    request: AuthRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_dao: FromDishka[LinkedDeviceDao],
    auth_dao: FromDishka[AuthTokenDao],
    uow: FromDishka[UnitOfWork],
    remnawave_sdk: FromDishka[PanelClient],
) -> dict:
    return await _create_auth_token(request, auth, device_dao, auth_dao, uow, remnawave_sdk)


async def _create_auth_token(
    request: AuthRequest,
    auth: DeviceAuthContext,
    device_dao: LinkedDeviceDao,
    auth_dao: AuthTokenDao,
    uow: UnitOfWork,
    remnawave_sdk: PanelClient,
) -> dict:
    device_id = _resolve_device_id(auth, request.device_id)
    auth_token = request.auth_token or secrets.token_urlsafe(24)
    prior_token = await auth_dao.get_by_token(auth_token)
    if prior_token is not None and (
        prior_token.device_id != device_id or prior_token.device_session_id != auth.session_id
    ):
        raise HTTPException(status_code=403, detail="Auth token belongs to a different session")

    existing = await device_dao.get_by_device_id(device_id)
    if not existing:
        await device_dao.upsert(LinkedDeviceDto(device_id=device_id))

    anonymous_user = await _get_anonymous_panel_user_by_device_id(device_id, remnawave_sdk)
    legacy_alias = str(anonymous_user.uuid) if anonymous_user and anonymous_user.uuid else None
    if anonymous_user and existing and existing.panel_user_id == anonymous_user.id:
        legacy_alias = legacy_alias or existing.panel_user_uuid
    _validate_auth_panel_identity(request, auth, anonymous_user, legacy_alias)

    created_token = await auth_dao.create(
        AuthTokenDto(
            token=auth_token,
            device_id=device_id,
            panel_user_uuid=legacy_alias,
            panel_user_id=anonymous_user.id if anonymous_user else None,
            device_session_id=auth.session_id,
        )
    )
    if created_token.device_id != device_id or created_token.device_session_id != auth.session_id:
        raise HTTPException(status_code=403, detail="Auth token belongs to a different session")
    await uow.commit()

    return {"success": True, "data": {"auth_token": auth_token}}


def _matches_auth_panel_identity(
    request: AuthRequest, user_id: int | None, legacy_uuid: str | None
) -> bool:
    return (request.panel_user_id is None or request.panel_user_id == user_id) and (
        request.panel_user_uuid is None or request.panel_user_uuid == legacy_uuid
    )


def _validate_auth_panel_identity(
    request: AuthRequest,
    auth: DeviceAuthContext,
    anonymous_user: RemnaUserDto | None,
    legacy_alias: str | None,
) -> None:
    anonymous_matches = anonymous_user is not None and _matches_auth_panel_identity(
        request, anonymous_user.id, legacy_alias
    )
    current_matches = auth.telegram_id is not None and _matches_auth_panel_identity(
        request, auth.panel_user_id, auth.panel_user_uuid
    )
    if (request.panel_user_id is not None or request.panel_user_uuid is not None) and not (
        anonymous_matches or current_matches
    ):
        raise HTTPException(status_code=403, detail="Panel user does not belong to this device")


@router.get("/auth/status")
@inject
async def check_auth_status(
    token: str = Query(...),
    auth_dao: FromDishka[AuthTokenDao] = None,  # type: ignore[assignment]
) -> dict:
    row = await auth_dao.get_by_token(token)
    if not row:
        return {"success": False, "message": "Token not found"}

    if row.status == "completed":
        return {
            "success": True,
            "data": {
                "status": "completed",
                "telegram_id": row.telegram_id,
                "short_uuid": row.short_uuid,
            },
        }

    return {
        "success": True,
        "data": {"status": "pending", "telegram_id": None, "short_uuid": None},
    }


# ── Device management endpoints ──────────────────────────────────
@router.get("/device/traffic")
@inject
async def get_device_traffic(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_id: Optional[str] = Query(default=None),
    device_dao: FromDishka[LinkedDeviceDao] = None,  # type: ignore[assignment]
) -> dict:
    resolved_device_id = _resolve_device_id(auth, device_id)
    device = await device_dao.get_by_device_id(resolved_device_id)
    anon_bytes = device.anon_traffic_bytes if device else 0
    return {"success": True, "data": {"anon_traffic_bytes": anon_bytes or 0}}


@router.post("/device/register")
@inject
async def register_device(
    request: DeviceRegisterRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_dao: FromDishka[LinkedDeviceDao],
    remnawave: FromDishka[Remnawave],
    uow: FromDishka[UnitOfWork],
) -> dict:
    device_id = _resolve_device_id(auth, request.device_id)
    telegram_id = _resolve_telegram_id(auth, request.telegram_id)

    panel_user = await _get_panel_user_by_telegram_id(telegram_id, remnawave)
    if panel_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="telegram_id not authenticated",
        )

    panel_user_uuid = str(panel_user.uuid) if panel_user.uuid else None
    short_uuid = str(panel_user.short_uuid) if panel_user.short_uuid else None
    binding = await bind_linked_device(
        device_dao,
        device_id=device_id,
        telegram_id=telegram_id,
        device_limit=_get_device_limit(panel_user),
        panel_user_uuid=panel_user_uuid,
        panel_user_id=getattr(panel_user, "id", None),
        short_uuid=short_uuid,
        panel_device_ids=await _get_panel_device_ids(panel_user, remnawave),
        device_name=request.device_name,
        device_type=request.device_type,
        platform=request.platform or auth.platform,
    )
    if not binding.is_bound:
        return {"success": False, "message": binding.message}

    await uow.commit()

    return {"success": True, "data": None}


async def _would_create_referral_cycle(
    referral_dao: ReferralDao,
    referred_user_id: int,
    referrer_user_id: int,
) -> bool:
    current_user_id = referrer_user_id
    visited: set[int] = set()

    while current_user_id not in visited:
        if current_user_id == referred_user_id:
            return True

        visited.add(current_user_id)
        referral = await referral_dao.get_by_referred_id(current_user_id)
        if referral is None:
            return False
        current_user_id = referral.referrer.id

    # Do not attach a new user to an already corrupted cyclic chain.
    return True


_REFERRER_ERROR_LIMIT = 20
_REFERRER_ERROR_LIMIT_SCRIPT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then
    return {1, redis.call('TTL', KEYS[1])}
end
if ARGV[3] == '1' then
    count = redis.call('INCR', KEYS[1])
    if count == 1 then
        redis.call('EXPIRE', KEYS[1], ARGV[2])
    end
end
return {0, redis.call('TTL', KEYS[1])}
"""


async def _enforce_referrer_error_limit(
    redis: Redis, telegram_id: int, *, record_error: bool = False
) -> None:
    result = cast(
        Awaitable[list[int]],
        redis.eval(
            _REFERRER_ERROR_LIMIT_SCRIPT,
            1,
            f"rate_limit:tobevpn:referrer:errors:{telegram_id}",
            _REFERRER_ERROR_LIMIT,
            TIME_1D,
            int(record_error),
        ),
    )
    blocked, ttl = await result
    if blocked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Referrer assignment error limit exceeded",
            headers={"Retry-After": str(max(1, int(ttl)))},
        )


async def _reject_referrer_assignment(
    redis: Redis, telegram_id: int, *, status_code: int, detail: str
) -> NoReturn:
    await _enforce_referrer_error_limit(redis, telegram_id, record_error=True)
    raise HTTPException(status_code=status_code, detail=detail)


async def _set_device_referrer(
    request: SetReferrerRequest,
    auth: DeviceAuthContext,
    user_dao: UserDao,
    referral_dao: ReferralDao,
    settings_dao: SettingsDao,
    attach_referral: AttachReferral,
    redis: Redis,
) -> dict:
    referred_telegram_id = _resolve_telegram_id(auth, None)
    referred = await user_dao.get_by_telegram_id(referred_telegram_id)
    existing_referral = (
        await referral_dao.get_by_referred_id(referred.id) if referred is not None else None
    )
    if existing_referral and existing_referral.referrer.telegram_id == request.referrer_id:
        return {
            "success": True,
            "data": {"referrer_id": request.referrer_id, "created": False},
        }

    await _enforce_referrer_error_limit(redis, referred_telegram_id)
    if referred is None:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Current Remnashop user not found",
        )

    referrer = await user_dao.get_by_telegram_id(request.referrer_id)
    if referrer is None:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Referrer not found",
        )

    if referrer.id == referred.id:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_409_CONFLICT,
            detail="A user cannot refer themselves",
        )

    if existing_referral is not None:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_409_CONFLICT,
            detail="A different referrer is already assigned",
        )

    settings = await settings_dao.get()
    if not settings.referral.enable:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_409_CONFLICT,
            detail="Referral program is disabled",
        )

    if await _would_create_referral_cycle(referral_dao, referred.id, referrer.id):
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_409_CONFLICT,
            detail="The referrer would create a referral cycle",
        )

    attached_referrer = await attach_referral.system(
        AttachReferralDto(
            user_id=referred.id,
            referral_code=referrer.referral_code,
        )
    )
    if attached_referrer is None:
        await _reject_referrer_assignment(
            redis,
            referred_telegram_id,
            status_code=status.HTTP_409_CONFLICT,
            detail="Unable to assign referrer",
        )

    return {
        "success": True,
        "data": {"referrer_id": request.referrer_id, "created": True},
    }


@router.post("/device/referrer", responses={429: {"description": "Referrer error limit exceeded"}})
@inject
async def set_device_referrer(
    request: SetReferrerRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    referral_dao: FromDishka[ReferralDao],
    settings_dao: FromDishka[SettingsDao],
    attach_referral: FromDishka[AttachReferral],
    redis: FromDishka[Redis],
) -> dict:
    return await _set_device_referrer(
        request=request,
        auth=auth,
        user_dao=user_dao,
        referral_dao=referral_dao,
        settings_dao=settings_dao,
        attach_referral=attach_referral,
        redis=redis,
    )


async def _get_user_referrals(
    auth: DeviceAuthContext,
    user_dao: UserDao,
    referral_dao: ReferralDao,
    bot_service: BotService,
    limit: int,
    offset: int,
) -> ToBeVpnReferralsResponse:
    telegram_id = _resolve_telegram_id(auth, None)
    user = await user_dao.get_by_telegram_id(telegram_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Current Remnashop user not found",
        )

    total = await referral_dao.get_referrals_count(user.id)
    current_referral = await referral_dao.get_by_referred_id(user.id)
    referrals = await referral_dao.get_referrals_list(
        user.id,
        limit=limit,
        offset=offset,
    )
    referral_url = await bot_service.get_referral_url(user.referral_code)

    referrer = None
    if current_referral is not None:
        referrer = ToBeVpnReferralUserResponse(
            telegram_id=current_referral.referrer.telegram_id,
            display_name=current_referral.referrer.name,
        )

    return ToBeVpnReferralsResponse(
        data=ToBeVpnReferralDataResponse(
            referral_code=user.referral_code,
            referral_url=referral_url,
            referrer=referrer,
            total=total,
            referals=[
                ToBeVpnReferralListItemResponse(
                    telegram_id=referral.referred.telegram_id,
                    display_name=referral.referred.name,
                    level=int(referral.level),
                    created_at=referral.created_at,
                )
                for referral in referrals
            ],
            limit=limit,
            offset=offset,
        )
    )


@router.get("/referrals", response_model=ToBeVpnReferralsResponse)
@inject
async def get_user_referrals(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    referral_dao: FromDishka[ReferralDao],
    bot_service: FromDishka[BotService],
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ToBeVpnReferralsResponse:
    """Return the current authenticated user's referrals."""
    return await _get_user_referrals(
        auth=auth,
        user_dao=user_dao,
        referral_dao=referral_dao,
        bot_service=bot_service,
        limit=limit,
        offset=offset,
    )


@router.get("/user/stats/yearly", response_model=ToBeVpnUserYearlyStatsResponse)
@inject
async def get_user_yearly_stats(
    response: Response,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    statistics_dao: FromDishka[UserStatisticsDao],
    remnawave: FromDishka[Remnawave],
    traffic_ranking: FromDishka[LifetimeTrafficRanking],
    yearly_rewards: FromDishka[YearlyRewardService],
    year: Annotated[
        int | None, Query(description="UTC calendar year from 2024 through the current year.")
    ] = None,
) -> ToBeVpnUserYearlyStatsResponse:
    """Return this user's statistics for the requested or current year and lifetime VPN traffic."""
    telegram_id = _resolve_telegram_id(auth, None)
    user = await user_dao.get_by_telegram_id(telegram_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Current Remnashop user not found",
        )

    now = _utcnow()
    stats_year = now.year if year is None else year
    if not 2024 <= stats_year <= now.year:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"year must be between 2024 and {now.year}",
        )

    period_start = datetime(stats_year, 1, 1, tzinfo=timezone.utc)
    period_end = (
        datetime(stats_year + 1, 1, 1, tzinfo=timezone.utc) if stats_year < now.year else now
    )
    yearly = await statistics_dao.get_yearly_stats(user.id, period_start, period_end)
    traffic_lifetime_bytes = None
    try:
        panel_users = await remnawave.get_users_by_telegram_id(telegram_id)
        if panel_users:
            traffic_lifetime_bytes = sum(
                int(panel_user.lifetime_used_traffic_bytes) for panel_user in panel_users
            )
    except Exception as error:
        logger.warning("Could not read lifetime traffic from Remnawave: {}", error)

    traffic_percentile = (
        await traffic_ranking.get_percentile(telegram_id, traffic_lifetime_bytes)
        if traffic_lifetime_bytes is not None
        else None
    )
    reward = await yearly_rewards.get_reward(user, year, yearly, now)
    response.headers["Cache-Control"] = "private, no-store"

    return ToBeVpnUserYearlyStatsResponse(
        data=ToBeVpnUserYearlyStatsData(
            **asdict(yearly),
            period_start=period_start,
            period_end=period_end,
            registered_at=user.created_at,
            days_since_registration=user.age_days,
            traffic_lifetime_bytes=traffic_lifetime_bytes,
            traffic_percentile=traffic_percentile,
            reward=ToBeVpnYearlyReward(**asdict(reward)) if reward is not None else None,
        ),
    )


@router.post("/device/unlink")
@inject
async def unlink_device(
    request: DeviceUnlinkRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_dao: FromDishka[LinkedDeviceDao],
    session_dao: FromDishka[DeviceSessionDao],
    subscription_dao: FromDishka[SubscriptionDao],
    user_dao: FromDishka[UserDao],
    notifier: FromDishka[Notifier],
    remnawave: FromDishka[Remnawave],
    uow: FromDishka[UnitOfWork],
) -> dict:
    telegram_id = _resolve_telegram_id(auth, request.telegram_id)
    device_id = _resolve_unlink_device_id(auth, request.device_id)

    panel_user = await _get_panel_user_by_telegram_id(telegram_id, remnawave)
    if panel_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="telegram_id not authenticated",
        )

    devices = await remnawave.get_devices(remote_user_ref(panel_user))
    if not any(device.hwid == device_id for device in devices):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device is not linked to current Telegram user",
        )

    await device_dao.lock_binding_by_telegram_id(telegram_id)
    linked_device = await device_dao.get_by_device_id(device_id)
    if linked_device and linked_device.telegram_id not in (None, telegram_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device is linked to another Telegram user",
        )

    remaining_devices = await remnawave.delete_device(remote_user_ref(panel_user), device_id)
    await device_dao.unlink(device_id, telegram_id)
    await session_dao.revoke(device_id)

    should_reset_subscription_link = request.reset_subscription and device_id != auth.device_id
    revoked_user = (
        await remnawave.revoke_subscription(remote_user_ref(panel_user))
        if should_reset_subscription_link
        else None
    )
    updated_subscription = None
    subscription_changed = False
    updated_devices = 0
    subscription_url = None
    notification_sent = False
    if revoked_user is not None:
        subscription_url = revoked_user.subscription_url
        updated_subscription, subscription_changed = await _sync_subscription_from_panel_user(
            revoked_user,
            user_dao,
            subscription_dao,
            remnawave,
        )
        updated_devices = await _sync_linked_devices_subscription_identity(revoked_user, device_dao)

    response_subscription = updated_subscription
    if not request.reset_subscription:
        subscription_url = panel_user.subscription_url
        user = await user_dao.get_by_telegram_id(telegram_id)
        response_subscription = (
            await subscription_dao.get_current(user.id) if user is not None else None
        )

    await uow.commit()

    data = {
        "remaining_devices": remaining_devices,
        "subscription_url": subscription_url,
        "subscription_link_reset": should_reset_subscription_link and revoked_user is not None,
        "bot_subscription_updated": bool(updated_subscription),
        "bot_subscription_changed": subscription_changed,
        "linked_devices_updated": updated_devices,
        "notification_sent": notification_sent,
    }
    if response_subscription:
        data.update(_build_current_plan_data(response_subscription))

    if revoked_user is not None:
        user = await user_dao.get_by_telegram_id(telegram_id)
        if user is None:
            logger.warning(
                f"Subscription was reissued during device unlink, but user '{telegram_id}' "
                "was not found for notification"
            )
        else:
            try:
                await notifier.notify_user(
                    user=user,
                    payload=MessagePayloadDto(
                        i18n_key="ntf-devices.subscription-link-reset",
                        i18n_kwargs={
                            "subscription_url": html.escape(subscription_url or "", quote=False)
                        },
                        delete_after=None,
                    ),
                )
                data["notification_sent"] = True
            except Exception as e:
                logger.warning(
                    f"Failed to notify user '{telegram_id}' about subscription reissue: {e}"
                )

    return {"success": True, "data": data}


@router.get("/devices")
@inject
async def get_devices(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    subscription_dao: FromDishka[SubscriptionDao],
    telegram_id: Optional[int] = Query(default=None),
    remnawave: FromDishka[Remnawave] = None,  # type: ignore[assignment]
) -> dict:
    resolved_telegram_id = _resolve_telegram_id(auth, telegram_id)
    panel_user = await _get_panel_user_by_telegram_id(resolved_telegram_id, remnawave)
    if panel_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="telegram_id not authenticated",
        )

    devices = await remnawave.get_devices(remote_user_ref(panel_user))
    owner = await user_dao.get_by_telegram_id(resolved_telegram_id)
    current = await subscription_dao.get_current(owner.id) if owner else None
    names = (
        await subscription_dao.get_device_names(current.id)
        if current and matches_panel_user(current, panel_user)
        else {}
    )
    return {
        "success": True,
        "data": {
            "current_count": len(devices),
            "max_devices": _get_device_limit(panel_user),
            "devices": [
                _build_hwid_device_data(device, names.get(device.hwid)) for device in devices
            ],
        },
    }


# Purchase plans endpoint
@router.get("/purchase/plans")
@inject
async def get_available_purchase_plans(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    subscription_dao: FromDishka[SubscriptionDao],
    payment_gateway_dao: FromDishka[PaymentGatewayDao],
    settings_dao: FromDishka[SettingsDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    match_plan: FromDishka[MatchPlan],
    pricing_service: FromDishka[PricingService],
    bot_service: FromDishka[BotService],
    telegram_id: Optional[int] = Query(default=None),
) -> dict:
    resolved_telegram_id = _resolve_telegram_id(auth, telegram_id)
    user = await user_dao.get_by_telegram_id(resolved_telegram_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    plans = await get_available_plans.system(user)
    current_subscription = await subscription_dao.get_current(user.id)
    gateways = await payment_gateway_dao.get_active()
    checkout = (await settings_dao.get_fresh()).extra
    renewable_plan_id = None

    if current_subscription and not current_subscription.is_unlimited and plans:
        renewable_plan = await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=plans)
        )
        renewable_plan_id = renewable_plan.id if renewable_plan else None

    return {
        "success": True,
        "data": {
            "telegram_id": resolved_telegram_id,
            "effective_discount_percent": pricing_service.get_effective_discount(user),
            "plans": [
                await _build_purchase_plan_data(
                    plan=plan,
                    user=user,
                    current_subscription=current_subscription,
                    renewable_plan_id=renewable_plan_id,
                    gateways=gateways,
                    pricing_service=pricing_service,
                    bot_service=bot_service,
                    checkout=checkout,
                )
                for plan in sorted(plans, key=lambda item: item.order_index)
            ],
        },
    }


@router.get("/subscription/current-plan")
@inject
async def get_current_subscription_plan(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    subscription_dao: FromDishka[SubscriptionDao],
    get_available_plans: FromDishka[GetAvailablePlans],
    match_plan: FromDishka[MatchPlan],
    bot_service: FromDishka[BotService],
    remnawave: FromDishka[Remnawave],
) -> dict:
    resolved_telegram_id = _resolve_telegram_id(auth, None)
    user = await user_dao.get_by_telegram_id(resolved_telegram_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    current_subscription = await subscription_dao.get_current(user.id)

    if not current_subscription:
        return {
            "success": True,
            "data": {
                "telegram_id": resolved_telegram_id,
                "name": user.name,
                "username": user.username,
                "is_admin": user.is_privileged,
                "renewal_url": None,
                "current_plan": None,
                "subscription": None,
            },
        }

    renewal_url = None
    if not current_subscription.is_unlimited:
        plans = await get_available_plans.system(user)
        renewable_plan = await match_plan.system(
            MatchPlanDto(plan_snapshot=current_subscription.plan_snapshot, plans=plans)
        )
        duration_days = current_subscription.plan_snapshot.duration
        if (
            renewable_plan
            and renewable_plan.id is not None
            and renewable_plan.get_duration(duration_days)
        ):
            renewal_url = await bot_service.get_purchase_url(renewable_plan.id, duration_days)

    traffic_reset_at = await get_subscription_traffic_reset_at(current_subscription, remnawave)

    return {
        "success": True,
        "data": {
            "telegram_id": resolved_telegram_id,
            "name": user.name,
            "username": user.username,
            "is_admin": user.is_privileged,
            "renewal_url": renewal_url,
            **_build_current_plan_data(current_subscription, traffic_reset_at=traffic_reset_at),
        },
    }


@router.get(
    "/user/avatar",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}}, "description": "Telegram profile photo"},
        404: {"description": "Telegram profile photo not found"},
        429: {"description": "Avatar request rate limit exceeded"},
    },
)
@inject
async def get_user_avatar(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    bot: FromDishka[Bot],
    redis: FromDishka[Redis],
) -> Response:
    telegram_id = _resolve_telegram_id(auth, None)
    device_id = _resolve_device_id(auth, None)
    await _enforce_avatar_rate_limit(redis, device_id)

    cached_avatar = _avatar_cache.get(telegram_id)
    if cached_avatar is not None:
        return Response(
            content=cached_avatar,
            media_type="image/jpeg",
            headers={"Cache-Control": _AVATAR_CACHE_CONTROL},
        )

    try:
        profile_photos = await bot.get_user_profile_photos(telegram_id, limit=1)
        if not profile_photos.photos:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Telegram profile photo not found",
            )

        photo = profile_photos.photos[0][-1]
        file = await bot.get_file(photo.file_id)
        if not file.file_path:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Telegram profile photo is unavailable",
            )

        destination = BytesIO()
        await bot.download_file(file.file_path, destination=destination)
        avatar = destination.getvalue()
    except TelegramAPIError as e:
        logger.warning(f"Failed to fetch Telegram avatar for user '{telegram_id}': {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to fetch Telegram profile photo",
        ) from e

    try:
        _avatar_cache[telegram_id] = avatar
    except ValueError:
        logger.warning(f"Telegram avatar for user '{telegram_id}' exceeds avatar cache limit")

    return Response(
        content=avatar,
        media_type="image/jpeg",
        headers={"Cache-Control": _AVATAR_CACHE_CONTROL},
    )


@router.post("/user/promocodes/activate")
@inject
async def activate_promocode_for_device(
    request: PromocodeActivateRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    activate_promocode: FromDishka[ActivatePromocode],
) -> dict:
    telegram_id = _resolve_telegram_id(auth, None)
    user = await user_dao.get_by_telegram_id(telegram_id)
    if not user:
        raise _build_promocode_http_error(
            status.HTTP_404_NOT_FOUND,
            "USER_NOT_FOUND",
            "User not found",
        )

    try:
        promo = await activate_promocode(
            user,
            ActivatePromocodeDto(
                code=request.code,
                user=user,
                request_id=request.request_id,
            ),
        )
    except PromocodeIdempotencyConflictError as e:
        raise _build_promocode_http_error(
            status.HTTP_409_CONFLICT,
            "PROMOCODE_REQUEST_ID_CONFLICT",
            "request_id was already used for another promocode activation",
        ) from e
    except PromocodeError as e:
        raise _build_promocode_http_error(
            status.HTTP_400_BAD_REQUEST,
            "PROMOCODE_INVALID",
            "Promocode is invalid, unavailable, or already activated",
        ) from e

    return {
        "success": True,
        "data": {
            "request_id": str(request.request_id),
            "code": promo.code,
            "reward_type": promo.reward_type.value,
            "reward": promo.reward,
            "reset_traffic": promo.reset_traffic,
            "plan_snapshot": _build_promocode_plan_snapshot(promo.plan_snapshot),
        },
    }


@router.get("/user/promocodes")
@inject
async def get_applied_promocodes_for_device(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    user_dao: FromDishka[UserDao],
    promocode_dao: FromDishka[PromocodeDao],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    telegram_id = _resolve_telegram_id(auth, None)
    user = await user_dao.get_by_telegram_id(telegram_id)
    if not user:
        raise _build_promocode_http_error(
            status.HTTP_404_NOT_FOUND,
            "USER_NOT_FOUND",
            "User not found",
        )

    activations = await promocode_dao.get_activations_by_user(
        user.id,
        limit=limit,
        offset=offset,
    )
    total = await promocode_dao.get_activations_count_by_user(user.id)

    return {
        "success": True,
        "data": {
            "telegram_id": telegram_id,
            "total": total,
            "limit": limit,
            "offset": offset,
            "promocodes": [
                {
                    "activation_id": activation.activation_id,
                    "promocode_id": activation.promocode_id,
                    "code": activation.code,
                    "reward_type": activation.reward_type.value,
                    "reward": activation.reward,
                    "plan_snapshot": _build_promocode_plan_snapshot(activation.plan_snapshot),
                    "activated_at": _datetime_to_iso(activation.activated_at),
                }
                for activation in activations
            ],
        },
    }


# TV pairing endpoints
@router.post("/tv/pair/create")
@inject
async def tv_pair_create(
    request: TvPairCreateRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    pairing_dao: FromDishka[TvPairingDao],
    uow: FromDishka[UnitOfWork],
) -> dict:
    device_id = _resolve_device_id(auth, request.device_id)
    code = secrets.token_hex(8).upper()
    await pairing_dao.create(
        TvPairingCodeDto(code=code, device_id=device_id, device_session_id=auth.session_id)
    )
    await uow.commit()

    return {
        "success": True,
        "data": {"code": code, "expires_in": TV_PAIRING_TTL_SECONDS},
    }


@router.post("/tv/pair/confirm")
@inject
async def tv_pair_confirm(
    request: TvPairConfirmRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_dao: FromDishka[LinkedDeviceDao],
    pairing_dao: FromDishka[TvPairingDao],
    session_dao: FromDishka[DeviceSessionDao],
    remnawave: FromDishka[Remnawave],
    uow: FromDishka[UnitOfWork],
) -> dict:
    telegram_id = _resolve_telegram_id(auth, request.telegram_id)
    # Verify mobile user is authenticated (exists in devices or on panel)
    panel_user = await _get_panel_user_by_telegram_id(telegram_id, remnawave)
    if panel_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="telegram_id not authenticated",
        )

    # Verify code exists, is pending, and not expired
    pairing = await pairing_dao.get_by_code(request.code)
    if pairing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pairing code not found")
    if pairing.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Pairing code already used"
        )
    if pairing.created_at:
        age = (datetime.now(timezone.utc) - pairing.created_at).total_seconds()
        if age > TV_PAIRING_TTL_SECONDS:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Pairing code expired")

    panel_user_uuid = str(panel_user.uuid) if panel_user.uuid else None
    short_uuid = str(panel_user.short_uuid) if panel_user.short_uuid else None
    if not await pairing_dao.complete(request.code, telegram_id):
        await uow.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Pairing code already used",
        )

    binding = await bind_linked_device(
        device_dao,
        device_id=pairing.device_id,
        telegram_id=telegram_id,
        device_limit=_get_device_limit(panel_user),
        panel_user_uuid=panel_user_uuid,
        panel_user_id=getattr(panel_user, "id", None),
        short_uuid=short_uuid,
        panel_device_ids=await _get_panel_device_ids(panel_user, remnawave),
    )
    if not binding.is_bound:
        await uow.rollback()
        return {"success": False, "message": binding.message}

    if auth.verified_telegram_id == telegram_id and pairing.device_session_id is not None:
        await session_dao.verify_telegram(pairing.device_id, pairing.device_session_id, telegram_id)

    await uow.commit()

    return {"success": True, "data": None}


@router.get("/tv/pair/status")
@inject
async def tv_pair_status(
    code: str = Query(...),
    pairing_dao: FromDishka[TvPairingDao] = None,  # type: ignore[assignment]
    remnawave: FromDishka[Remnawave] = None,  # type: ignore[assignment]
) -> dict:
    pairing = await pairing_dao.get_by_code(code)
    if pairing is None:
        return {"success": False, "message": "Pairing code not found"}

    if pairing.status == "completed":
        panel_user = None
        if pairing.telegram_id is not None:
            try:
                panel_users = await remnawave.get_users_by_telegram_id(pairing.telegram_id)
                if panel_users:
                    panel_user = panel_users[0]
            except Exception:
                logger.warning(f"Failed to fetch panel user for telegram '{pairing.telegram_id}'")

        return {
            "success": True,
            "data": {
                "status": "completed",
                "telegram_id": pairing.telegram_id,
                "short_uuid": (str(panel_user.short_uuid) if panel_user else None),
                "panel_user_uuid": (
                    str(panel_user.uuid) if panel_user and panel_user.uuid else None
                ),
                "panel_user_id": panel_user.id if panel_user else None,
            },
        }

    if pairing.created_at:
        age = (datetime.now(timezone.utc) - pairing.created_at).total_seconds()
        if age > TV_PAIRING_TTL_SECONDS:
            return {
                "success": True,
                "data": {"status": "expired", "telegram_id": None},
            }

    return {
        "success": True,
        "data": {"status": "pending", "telegram_id": None},
    }


# ── Panel proxy endpoints (for mobile/TV — keeps token server-side) ──
@router.get("/panel/user-by-telegram/{telegram_id}")
@inject
async def proxy_user_by_telegram(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    telegram_id: int,
    remnawave: FromDishka[Remnawave],
) -> dict:
    _resolve_telegram_id(auth, telegram_id)
    try:
        users = await remnawave.get_users_by_telegram_id(telegram_id)
        if not users:
            return {"response": []}
        return {"response": [u.model_dump(mode="json", by_alias=False) for u in users]}
    except Exception as e:
        logger.warning(f"proxy_user_by_telegram failed: {e}")
        return {"response": []}


@router.get("/panel/nodes")
@inject
async def proxy_nodes(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    remnawave_sdk: FromDishka[PanelClient],
) -> dict:
    del auth
    try:
        response = await remnawave_sdk.nodes.get_all_nodes()
        return {"response": [n.model_dump(mode="json", by_alias=False) for n in response.root]}
    except Exception as e:
        logger.warning(f"proxy_nodes failed: {e}")
        return {"response": []}


@router.get("/panel/sub/{short_uuid}/info", deprecated=True)
@inject
async def proxy_sub_info(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    short_uuid: str,
    remnawave_sdk: FromDishka[PanelClient],
) -> dict:
    _ensure_subscription_short_uuid_access(auth, short_uuid)
    try:
        info = await remnawave_sdk.subscription.get_subscription_info_by_short_uuid(short_uuid)
        if info is None:
            return {
                "response": {
                    "is_found": False,
                    "user": None,
                    "links": None,
                    "subscription_url": None,
                }
            }
        data = info.model_dump(mode="json", by_alias=False)
        if data.get("is_found") and isinstance(data.get("user"), dict):
            traffic_reset_at = None
            try:
                panel_user = await _get_panel_user_by_subscription_short_uuid(
                    short_uuid, remnawave_sdk
                )
                if panel_user is not None:
                    traffic_reset_at = get_panel_traffic_reset_at(panel_user)
            except Exception as e:
                logger.warning(
                    f"Could not fetch traffic reset data for subscription '{short_uuid}': {e}"
                )

            data["user"]["next_traffic_reset_at"] = _datetime_to_iso(traffic_reset_at)
            data["user"]["next_traffic_reset_at_ts"] = _datetime_to_timestamp(traffic_reset_at)
        return {"response": data}
    except Exception as e:
        logger.warning(f"proxy_sub_info failed: {e}")
        return {
            "response": {
                "is_found": False,
                "user": None,
                "links": None,
                "subscription_url": None,
            }
        }


# ── Panel subscription management (keeps panel logic server-side) ──
@router.post("/panel/sub/{short_uuid}/revoke", include_in_schema=False)
@router.post("/panel/sub/{short_uuid}/reset")
@inject
async def reset_panel_subscription(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    short_uuid: str,
    remnawave: FromDishka[Remnawave],
    remnawave_sdk: FromDishka[PanelClient],
    user_dao: FromDishka[UserDao],
    subscription_dao: FromDishka[SubscriptionDao],
    device_dao: FromDishka[LinkedDeviceDao],
    uow: FromDishka[UnitOfWork],
) -> dict:
    panel_user = await _get_panel_user_for_subscription_action(
        auth=auth,
        short_uuid=short_uuid,
        remnawave=remnawave,
        remnawave_sdk=remnawave_sdk,
    )
    if panel_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Panel user not found")

    revoked_user = await remnawave.revoke_subscription(remote_user_ref(panel_user))
    if revoked_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Panel user not found")

    updated_subscription, subscription_changed = await _sync_subscription_from_panel_user(
        revoked_user,
        user_dao,
        subscription_dao,
        remnawave,
    )
    updated_devices = await _sync_linked_devices_subscription_identity(revoked_user, device_dao)
    await uow.commit()

    data = {
        **_build_panel_user_data(revoked_user),
        "subscription_url": revoked_user.subscription_url,
        "bot_subscription_updated": bool(updated_subscription),
        "bot_subscription_changed": subscription_changed,
        "linked_devices_updated": updated_devices,
    }
    if updated_subscription:
        data.update(
            _build_current_plan_data(
                updated_subscription, traffic_reset_at=get_panel_traffic_reset_at(revoked_user)
            )
        )

    return {"success": True, "data": data}


# ── Device user management (keeps panel logic server-side) ────────
class EnsureUserRequest(BaseModel):
    device_id: Optional[str] = None


class SaveEmailRequest(BaseModel):
    panel_user_uuid: Optional[str] = None
    panel_user_id: Optional[int] = None
    email: EmailStr


@router.post("/device/bootstrap")
@inject
async def bootstrap_device_session(
    request: DeviceBootstrapRequest,
    config: FromDishka[AppConfig],
    cryptographer: FromDishka[Cryptographer],
    session_dao: FromDishka[DeviceSessionDao],
    device_dao: FromDishka[LinkedDeviceDao],
    uow: FromDishka[UnitOfWork],
) -> dict:
    existing_device = await device_dao.get_by_device_id(request.device_id)
    if existing_device is None:
        existing_device = await device_dao.upsert(
            LinkedDeviceDto(device_id=request.device_id, platform=request.platform)
        )
    elif request.platform and request.platform != existing_device.platform:
        existing_device = await device_dao.upsert(
            _merge_linked_device(existing_device, platform=request.platform)
        )

    current_session = await session_dao.get_by_device_id(request.device_id)
    session, access_token, refresh_token = _generate_session_tokens(
        device_id=request.device_id,
        platform=request.platform,
        integrity_token=request.integrity_token,
        config=config,
        cryptographer=cryptographer,
        current_session=current_session,
    )
    await session_dao.upsert(session)
    await uow.commit()

    return {
        "success": True,
        "data": _build_session_response(
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_at=session.access_expires_at,
            refresh_expires_at=session.refresh_expires_at,
            linked_device=existing_device,
        ),
    }


@router.post("/device/refresh")
@inject
async def refresh_device_session(
    request: DeviceRefreshRequest,
    config: FromDishka[AppConfig],
    cryptographer: FromDishka[Cryptographer],
    session_dao: FromDishka[DeviceSessionDao],
    device_dao: FromDishka[LinkedDeviceDao],
    uow: FromDishka[UnitOfWork],
) -> dict:
    refresh_token_hash = cryptographer.get_hash(request.refresh_token)
    current_session = await session_dao.get_by_refresh_token_hash(refresh_token_hash)
    if (
        not current_session
        or current_session.revoked_at
        or _is_expired(current_session.refresh_expires_at)
    ):
        raise _build_device_auth_unauthorized("Invalid or expired refresh token")

    session, access_token, refresh_token = _generate_session_tokens(
        device_id=current_session.device_id,
        platform=current_session.platform,
        integrity_token=None,
        config=config,
        cryptographer=cryptographer,
        current_session=current_session,
    )
    if not await session_dao.rotate(session, refresh_token_hash):
        raise _build_device_auth_unauthorized("Invalid or expired refresh token")
    linked_device = await device_dao.get_by_device_id(current_session.device_id)
    await uow.commit()

    return {
        "success": True,
        "data": _build_session_response(
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_at=session.access_expires_at,
            refresh_expires_at=session.refresh_expires_at,
            linked_device=linked_device,
        ),
    }


@router.post("/device/logout")
@inject
async def logout_device_session(
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    session_dao: FromDishka[DeviceSessionDao],
    uow: FromDishka[UnitOfWork],
) -> dict:
    if auth.device_id:
        await session_dao.revoke(auth.device_id)
        await uow.commit()

    return {"success": True, "data": None}


@router.post("/device/ensure-user")
@inject
async def ensure_user(  # noqa: C901
    request: EnsureUserRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    config: FromDishka[AppConfig],
    plan_dao: FromDishka[PlanDao],
    device_dao: FromDishka[LinkedDeviceDao],
    remnawave: FromDishka[Remnawave],
    remnawave_sdk: FromDishka[PanelClient],
    settings_dao: FromDishka[SettingsDao],
) -> dict:
    """Find or create an anonymous panel user for a device."""
    device_id = _resolve_device_id(auth, request.device_id)
    username = _build_device_username(device_id)
    linked_device = await device_dao.get_by_device_id(device_id)
    saved_anon_traffic = _get_saved_anon_traffic(linked_device)

    if _is_linked_device_bound(linked_device):
        linked_user = None
        if linked_device and (
            linked_device.panel_user_id is not None or linked_device.panel_user_uuid
        ):
            try:
                linked_user = await remnawave.get_user_by_uuid(device_user_ref(linked_device))
            except ValueError:
                linked_user = None
        if not linked_user and linked_device and linked_device.telegram_id is not None:
            linked_user = await _get_panel_user_by_telegram_id(
                linked_device.telegram_id,
                remnawave,
            )
        if not linked_user:
            return {
                "success": False,
                "message": "Device is linked but panel user was not found",
            }

        return {
            "success": True,
            "data": _build_panel_user_data(
                linked_user,
                anon_traffic_bytes=saved_anon_traffic,
                is_anonymous=False,
            ),
        }

    # Try to find existing user
    try:
        user = await _get_anonymous_panel_user_by_device_id(device_id, remnawave_sdk)
        if user:
            try:
                await _ensure_panel_user_device_comment(
                    remnawave_sdk,
                    user,
                    device_id,
                    saved_anon_traffic,
                )
            except Exception as e:
                logger.warning(f"ensure_user failed to save device_id comment: {e}")
            return {
                "success": True,
                "data": _build_panel_user_data(
                    user,
                    extra_traffic_used_bytes=saved_anon_traffic,
                    is_anonymous=True,
                ),
            }
    except Exception as e:
        logger.warning(f"ensure_user lookup failed: {e}")

    access = (await settings_dao.get_fresh()).access
    denial = access.registration_denial()
    if denial:
        message = (
            "Registration is closed"
            if denial == "REGISTRATION_CLOSED"
            else "Registration requires an invitation"
        )
        return {"success": False, "message": message, "code": denial}

    trial_plan = await _get_anonymous_trial_plan(plan_dao)
    if not trial_plan:
        return {"success": False, "message": "Trial plan is not configured"}

    duration_days = _get_plan_duration_days(trial_plan)
    if duration_days is None:
        logger.warning(f"ToBeVPN trial plan '{trial_plan.id}' has no durations")
        return {"success": False, "message": "Trial plan is not configured"}

    traffic_limit_bytes = _get_anonymous_trial_traffic_limit_bytes(config, trial_plan)
    effective_traffic_limit_bytes = _get_effective_anonymous_trial_traffic_limit_bytes(
        traffic_limit_bytes,
        saved_anon_traffic,
    )

    # Create an anonymous user with the trial plan metadata and remaining free limit.
    try:
        user = await remnawave_sdk.users.create_user(
            CreateUserRequestDto(
                username=username,
                traffic_limit_bytes=effective_traffic_limit_bytes,
                traffic_limit_strategy=trial_plan.traffic_limit_strategy,
                expire_at=days_to_datetime(duration_days),
                hwid_device_limit=trial_plan.device_limit,
                active_internal_squads=trial_plan.internal_squads,
                external_squad_uuid=trial_plan.external_squad,
                tag=trial_plan.tag,
                description=_build_anonymous_description(
                    trial_plan,
                    device_id,
                    saved_anon_traffic,
                ),
            )
        )
        return {
            "success": True,
            "data": _build_panel_user_data(
                user,
                extra_traffic_used_bytes=saved_anon_traffic,
                traffic_limit_bytes=traffic_limit_bytes,
                trial_plan_id=trial_plan.id,
                is_anonymous=True,
            ),
        }
    except ConflictError:
        # Race condition — user was created between lookup and create
        try:
            user = await remnawave_sdk.users.get_user_by_username(username)
            try:
                await _ensure_panel_user_device_comment(
                    remnawave_sdk,
                    user,
                    device_id,
                    saved_anon_traffic,
                )
            except Exception as e:
                logger.warning(f"ensure_user failed to save device_id comment: {e}")
            return {
                "success": True,
                "data": _build_panel_user_data(
                    user,
                    extra_traffic_used_bytes=saved_anon_traffic,
                    is_anonymous=True,
                ),
            }
        except Exception as e:
            logger.error(f"ensure_user re-lookup after conflict failed: {e}")
            return {"success": False, "message": "Failed to create user"}
    except Exception as e:
        logger.error(f"ensure_user create failed: {e}")
        return {"success": False, "message": "Failed to create user"}


@router.post("/device/save-email")
@inject
async def save_email(
    request: SaveEmailRequest,
    auth: Annotated[DeviceAuthContext, Depends(get_device_auth_context)],
    device_dao: FromDishka[LinkedDeviceDao],
    remnawave: FromDishka[Remnawave],
    remnawave_sdk: FromDishka[PanelClient],
) -> dict:
    """Update email on a panel user."""
    panel_user = None
    if auth.panel_user_id is not None or auth.panel_user_uuid:
        try:
            panel_user = await remnawave.get_user_by_uuid(
                panel_user_ref(auth.panel_user_uuid, auth.panel_user_id)
            )
        except ValueError:
            panel_user = None
    if panel_user is None and auth.telegram_id is not None:
        panel_user = await _get_panel_user_by_telegram_id(auth.telegram_id, remnawave)
    if panel_user is None and auth.device_id:
        panel_user = await _get_anonymous_panel_user_by_device_id(auth.device_id, remnawave_sdk)
    if panel_user is None:
        raise HTTPException(status_code=403, detail="Current device session has no panel user")
    legacy_alias = str(panel_user.uuid) if panel_user.uuid else auth.panel_user_uuid
    if request.panel_user_uuid is not None and request.panel_user_uuid != legacy_alias:
        raise HTTPException(
            status_code=403, detail="panel_user_uuid does not match current device session"
        )
    if request.panel_user_id is not None and request.panel_user_id != panel_user.id:
        raise HTTPException(
            status_code=403, detail="panel_user_id does not match current device session"
        )
    try:
        await remnawave_sdk.users.update_user_fields(
            remote_user_ref(panel_user), email=request.email
        )
        return {"success": True, "data": None}
    except NotFoundError:
        return {"success": False, "message": "User not found"}
    except Exception as e:
        logger.error(f"save_email failed: {e}")
        return {"success": False, "message": "Failed to save email"}

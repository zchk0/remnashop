import re
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from loguru import logger
from remnapy.enums import TrafficLimitStrategy

from src.application.common import Interactor
from src.application.common.dao import SettingsDao
from src.application.common.policy import Permission
from src.application.common.uow import UnitOfWork
from src.application.dto import SettingsDto, UserDto
from src.application.dto.settings import ExtraSettingsDto

COOLDOWN_MIN = 0
COOLDOWN_MAX = 8760  # 1 year in hours


@dataclass(frozen=True)
class ToggleResetFeatureDto:
    feature: str  # "device_single_reset" | "device_all_reset" | "link_reset" | "referral_reset"


class ToggleResetFeature(Interactor[ToggleResetFeatureDto, Optional[SettingsDto]]):
    required_permission = Permission.SETTINGS_EXTRA

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: ToggleResetFeatureDto) -> Optional[SettingsDto]:
        async with self.uow:
            settings = await self.settings_dao.get()
            feature = getattr(settings.extra, data.feature)
            feature.enabled = not feature.enabled
            updated = await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(f"{actor.log} Toggled {data.feature}.enabled: {feature.enabled}")
        return updated


class ToggleTrialChannelGuard(Interactor[None, Optional[SettingsDto]]):
    required_permission = Permission.SETTINGS_EXTRA

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: None) -> Optional[SettingsDto]:
        async with self.uow:
            settings = await self.settings_dao.get()
            settings.extra.trial_channel_guard = not settings.extra.trial_channel_guard
            updated = await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(
            f"{actor.log} Toggled trial_channel_guard: {settings.extra.trial_channel_guard}"
        )
        return updated


class ToggleMiniAppReserve(Interactor[None, Optional[SettingsDto]]):
    required_permission = Permission.SETTINGS_EXTRA

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: None) -> Optional[SettingsDto]:
        async with self.uow:
            settings = await self.settings_dao.get()
            settings.extra.mini_app_reserve = not settings.extra.mini_app_reserve
            updated = await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(f"{actor.log} Toggled mini_app_reserve: {settings.extra.mini_app_reserve}")
        return updated


@dataclass(frozen=True)
class UpdateResetCooldownDto:
    feature: str
    raw_value: str


class UpdateResetCooldown(Interactor[UpdateResetCooldownDto, Optional[SettingsDto]]):
    required_permission = Permission.SETTINGS_EXTRA

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: UpdateResetCooldownDto) -> Optional[SettingsDto]:
        hours = int(data.raw_value.strip())
        if hours < COOLDOWN_MIN or hours > COOLDOWN_MAX:
            raise ValueError(f"Cooldown must be between {COOLDOWN_MIN} and {COOLDOWN_MAX}")

        async with self.uow:
            settings = await self.settings_dao.get()
            feature = getattr(settings.extra, data.feature)
            feature.cooldown_hours = hours
            updated = await self.settings_dao.update(settings)
            await self.uow.commit()

        logger.info(f"{actor.log} Set {data.feature}.cooldown_hours: {hours}")
        return updated


class CycleSubscriptionSetting(Interactor[str, None]):
    required_permission = Permission.SETTINGS_EXTRA

    def __init__(self, uow: UnitOfWork, settings_dao: SettingsDao) -> None:
        self.uow = uow
        self.settings_dao = settings_dao

    async def _execute(self, actor: UserDto, data: str) -> None:
        async with self.uow:
            settings = await self.settings_dao.get_fresh(for_update=True)
            if data == "trial_captcha":
                modes = {"off": "always", "always": "surge", "surge": "off"}
                settings.extra.trial_captcha_mode = modes[settings.extra.trial_captcha_mode]
            elif data in {
                "grace_enabled",
                "expiry_disable_enabled",
                "revoke_trial_on_channel_leave",
                "revoke_trial_on_bot_block",
            }:
                setattr(settings.extra, data, not getattr(settings.extra, data))
            elif data.startswith("expiry "):
                set_expiry_options(settings.extra, data.removeprefix("expiry "))
            elif data == "subscription_limit":
                settings.extra.max_subscriptions = settings.extra.max_subscriptions % 10 + 1
            else:
                raise ValueError("Invalid subscription setting")
            await self.settings_dao.update(settings)
            await self.uow.commit()


def set_expiry_options(extra: ExtraSettingsDto, raw: str) -> None:
    key, _, value = raw.strip().partition(" ")
    value = value.strip().upper()
    if key == "squads":
        ids = [] if value == "-" else [str(UUID(i.strip())) for i in value.split(",")]
        extra.grace_squads = list(dict.fromkeys(ids))
    elif key == "external":
        extra.grace_external = None if value == "-" else str(UUID(value))
    elif key == "tag":
        if value != "-" and not re.fullmatch(r"[A-Z0-9_]{1,16}", value):
            raise ValueError("Invalid panel tag")
        extra.grace_tag = None if value == "-" else value
    elif key == "reset":
        extra.grace_strategy = TrafficLimitStrategy(value).value
    else:
        days, after, warn, mb = map(int, raw.split())
        if not (
            1 <= days <= 365 and 1 <= after <= 3650 and 0 <= warn < after and 0 <= mb <= 2**31 - 1
        ):
            raise ValueError("Invalid expiry settings")
        extra.grace_days = days
        extra.expiry_disable_after_days = after
        extra.expiry_disable_warn_days = warn
        extra.grace_traffic_mb = mb

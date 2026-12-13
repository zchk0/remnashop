from typing import Optional
from zoneinfo import ZoneInfo

from adaptix import Retort
from adaptix.conversion import ConversionRetort
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import SettingsDao
from src.application.dto import BlacklistSourceDto, SettingsDto
from src.core.constants import TTL_6H
from src.core.utils.time import shop_zone
from src.infrastructure.database.models import Settings
from src.infrastructure.redis.cache import invalidate_cache, provide_cache
from src.infrastructure.redis.keys import SETTINGS_PREFIX

from .base import BaseDaoImpl


async def get_shop_zone(session: AsyncSession) -> ZoneInfo:
    name = await session.scalar(
        select(Settings.notifications["shop_timezone"].as_string()).limit(1)
    )
    return shop_zone(name or "UTC")


class SettingsDaoImpl(SettingsDao, BaseDaoImpl):
    def __init__(
        self,
        session: AsyncSession,
        retort: Retort,
        conversion_retort: ConversionRetort,
        redis: Redis,
    ) -> None:
        self.session = session
        self.retort = retort
        self.conversion_retort = conversion_retort
        self.redis = redis

        self._convert_to_dto = self.conversion_retort.get_converter(Settings, SettingsDto)

    @invalidate_cache(key_builder=SETTINGS_PREFIX)
    async def create_default(self) -> SettingsDto:
        defaults = SettingsDto()
        defaults.blacklist.sources = [
            BlacklistSourceDto(
                id=1,
                name="remnashop/blacklist",
                url="https://raw.githubusercontent.com/remnashop/blacklist/main/blacklist.txt",
            )
        ]
        settings_data = self.retort.dump(defaults)
        settings_data.pop("id", None)
        db_settings = Settings(**settings_data)
        self.session.add(db_settings)

        await self.session.flush()

        logger.debug("Created default settings")
        return self._convert_to_dto(db_settings)

    async def exists(self) -> bool:
        stmt = select(Settings.id).limit(1)
        return await self.session.scalar(stmt) is not None

    @provide_cache(prefix=SETTINGS_PREFIX, ttl=TTL_6H)
    async def get(self) -> SettingsDto:
        return await self.get_fresh()

    async def get_fresh(self, *, for_update: bool = False) -> SettingsDto:
        stmt = select(Settings).limit(1).execution_options(populate_existing=True)
        if for_update:
            stmt = stmt.with_for_update()
        db_settings = await self.session.scalar(stmt)

        if not db_settings:
            # Invariant: CreateDefaultSettings seeds the row at startup before any
            # request reaches this DAO. A missing row here means the bootstrap did
            # not run — fail loudly instead of caching an uncommitted phantom whose
            # id would never match on a later update().
            raise RuntimeError("Settings row is missing; default settings were not initialized")

        logger.debug("Global settings retrieved")
        return self._convert_to_dto(db_settings)

    @invalidate_cache(key_builder=SETTINGS_PREFIX)
    async def update(self, settings: SettingsDto) -> Optional[SettingsDto]:
        if not settings.changed_data:
            logger.warning("No changes detected in settings, skipping update")
            return None

        values_to_update = self._serialize_for_update(settings, SettingsDto, Settings)

        stmt = (
            update(Settings)
            .where(Settings.id == settings.id)
            .values(**values_to_update)
            .returning(Settings)
        )
        db_settings = await self.session.scalar(stmt)

        if not db_settings:
            logger.warning(f"Failed to update settings with ID '{settings.id}': record not found")
            return None

        logger.debug(f"Settings updated with keys '{list(values_to_update.keys())}'")
        return self._convert_to_dto(db_settings)

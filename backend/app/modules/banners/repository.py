from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.models.banner import Banner
from app.core.enums import Locale
from app.modules.banners.dto import BannerDto, UploadBannerDto


class BannerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _to_dto(self, row: Banner) -> BannerDto:
        return BannerDto.model_validate(row, from_attributes=True)

    async def get(self, name: str, locale: Locale) -> Optional[BannerDto]:
        row = await self.session.scalar(
            select(Banner).where(Banner.name == name, Banner.locale == locale)
        )
        return self._to_dto(row) if row is not None else None

    async def list_all(self) -> list[BannerDto]:
        result = await self.session.execute(select(Banner).order_by(Banner.name, Banner.locale))
        return [self._to_dto(row) for row in result.scalars()]

    async def upsert(self, data: UploadBannerDto) -> BannerDto:
        row = await self.session.scalar(
            select(Banner).where(Banner.name == data.name, Banner.locale == data.locale)
        )
        if row is None:
            row = Banner(name=data.name, locale=data.locale)
            self.session.add(row)

        row.content_type = data.content_type
        row.extension = data.extension
        row.size_bytes = data.size_bytes

        await self.session.flush()
        await self.session.refresh(row)
        return self._to_dto(row)

    async def find_imported_file(self, path: str) -> Optional[bytes]:
        # only a shop moved from the fork has this table
        if not await self.session.scalar(
            text("SELECT to_regclass('fork_import.assets') IS NOT NULL")
        ):
            return None
        content: Optional[bytes] = await self.session.scalar(
            text("SELECT content FROM fork_import.assets WHERE path = :path"), {"path": path}
        )
        return content

    async def delete(self, name: str, locale: Locale) -> None:
        row = await self.session.scalar(
            select(Banner).where(Banner.name == name, Banner.locale == locale)
        )
        if row is not None:
            await self.session.delete(row)
            await self.session.flush()

    async def delete_all_named(self, name: str) -> list[BannerDto]:
        result = await self.session.execute(select(Banner).where(Banner.name == name))
        rows = list(result.scalars())
        deleted = [self._to_dto(row) for row in rows]
        for row in rows:
            await self.session.delete(row)
        await self.session.flush()
        return deleted

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.banners import restore_imported_banners
from app.modules.banners.repository import BannerRepository


async def _import(session: AsyncSession) -> None:
    await session.execute(text("CREATE SCHEMA IF NOT EXISTS fork_import"))
    await session.execute(text("CREATE TABLE fork_import.assets (path text, content bytea)"))
    await session.execute(
        text("INSERT INTO fork_import.assets VALUES ('banners/default.jpg', :content)"),
        {"content": b"imported"},
    )


async def test_a_new_media_volume_gets_the_imported_pictures(
    session: AsyncSession, banner_repository: BannerRepository, tmp_path: Path
) -> None:
    await _import(session)

    await restore_imported_banners(banner_repository, tmp_path)

    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files == [tmp_path / "fork" / "banners" / "default.jpg"]
    assert files[0].read_bytes() == b"imported"


async def test_a_replaced_picture_survives_a_restart(
    session: AsyncSession, banner_repository: BannerRepository, tmp_path: Path
) -> None:
    await _import(session)
    picture = tmp_path / "fork" / "banners" / "default.jpg"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"replaced")

    await restore_imported_banners(banner_repository, tmp_path)

    assert picture.read_bytes() == b"replaced"


async def test_a_shop_without_an_import_gets_nothing(
    banner_repository: BannerRepository, tmp_path: Path
) -> None:
    await restore_imported_banners(banner_repository, tmp_path)

    assert not list(tmp_path.iterdir())

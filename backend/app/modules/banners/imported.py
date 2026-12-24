from pathlib import Path
from typing import Final

from app.modules.banners.repository import BannerRepository

# pictures the import kept in the database, by their path under media/fork
_IMPORTED_BANNERS: Final[tuple[str, ...]] = ("banners/default.jpg", "banners/ru/earning.png")


async def restore_imported_banners(repository: BannerRepository, media_dir: Path) -> None:
    """Brings back the pictures a new media volume lacks; one already there stays as it is."""
    for name in _IMPORTED_BANNERS:
        path = media_dir / "fork" / name
        if path.exists():
            continue
        content = await repository.find_imported_file(name)
        if content is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_bytes(content)
        partial.replace(path)

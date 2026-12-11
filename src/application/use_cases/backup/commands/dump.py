import asyncio
import os
import zipfile
from collections.abc import Callable
from pathlib import Path

from src.application.common import Interactor
from src.application.dto import UserDto
from src.core.config import AppConfig
from src.core.constants import BACKUP_DIR
from src.core.utils.backup_provenance import sign_backup
from src.core.utils.postgres import run_postgres


async def _write_archive(work: Callable[[], None]) -> None:
    # Finish writing before the caller can clean up its temporary directory.
    task = asyncio.create_task(asyncio.to_thread(work))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def _create_private_file(path: Path) -> None:
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def _raise_walk_error(error: OSError) -> None:
    raise error


def _archive_assets(assets_dir: Path, destination: Path, crypt_key: str) -> None:
    backup_dir = BACKUP_DIR.resolve()
    if not assets_dir.is_dir() or assets_dir.resolve().is_relative_to(backup_dir):
        raise ValueError("Invalid assets directory")
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for directory, subdirectories, filenames in os.walk(assets_dir, onerror=_raise_walk_error):
            root = Path(directory)
            subdirectories[:] = [
                name
                for name in subdirectories
                if not (root / name).is_symlink() and (root / name).resolve() != backup_dir
            ]
            archive.write(root, root.relative_to(assets_dir.parent))
            for name in filenames:
                path = root / name
                if not path.is_symlink() and path.is_file():
                    archive.write(path, path.relative_to(assets_dir.parent))
    sign_backup(destination, crypt_key)


class CreateDatabaseDump(Interactor[Path, None]):
    required_permission = None

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    async def _execute(self, actor: UserDto, dump_file: Path) -> None:
        _create_private_file(dump_file)
        try:
            await run_postgres("pg_dump", self.config.database, "--file", str(dump_file))
            await _write_archive(
                lambda: sign_backup(dump_file, self.config.crypt_key.get_secret_value())
            )
        except BaseException:
            dump_file.unlink(missing_ok=True)
            raise


class CreateAssetsDump(Interactor[Path, None]):
    required_permission = None

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    async def _execute(self, actor: UserDto, zip_path: Path) -> None:
        destination = Path(f"{zip_path}.zip")
        _create_private_file(destination)
        try:
            await _write_archive(
                lambda: _archive_assets(
                    self.config.assets_dir, destination, self.config.crypt_key.get_secret_value()
                )
            )
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

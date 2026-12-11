import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath

from src.core.config.database import DatabaseConfig
from src.core.utils.postgres import run_postgres

_EMPTY_DATABASE_CHECK = """
SELECT pg_advisory_xact_lock(1745702456, 2);
DO $check$
BEGIN
    IF to_regnamespace('public') IS NULL OR EXISTS (
        SELECT FROM pg_namespace
        WHERE nspname NOT IN ('public', 'information_schema')
          AND left(nspname, 3) <> 'pg_'
    ) OR EXISTS (
        SELECT FROM pg_depend
        WHERE refclassid = 'pg_namespace'::regclass
          AND refobjid = to_regnamespace('public')::oid
    ) THEN
        RAISE EXCEPTION 'Restore target must be an empty PostgreSQL database';
    END IF;
END;
$check$;
"""
_MAX_ZIP_ENTRIES = 100_000


async def restore_database(archive: Path, database: DatabaseConfig, target: str) -> None:
    if target == database.name:
        raise ValueError("Choose a separate database for the restore")
    if not target or "=" in target or "/" in target or "\0" in target:
        raise ValueError("Specify a database name instead of a connection string")

    with tempfile.TemporaryDirectory() as directory:
        guard = Path(directory) / "check_database.sql"
        guard.write_text(_EMPTY_DATABASE_CHECK, encoding="utf-8")
        # The check and the SQL restore share one transaction. A failed
        # restore leaves the target empty and can be retried.
        await run_postgres(
            "psql",
            database,
            "--no-psqlrc",
            "--single-transaction",
            "--set=ON_ERROR_STOP=1",
            "--file",
            str(guard),
            "--file",
            str(archive),
            database_name=target,
        )


def _extract_assets(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if not entries or len(entries) > _MAX_ZIP_ENTRIES:
            raise ValueError("The assets ZIP has an invalid number of entries")
        if sum(entry.file_size for entry in entries) > shutil.disk_usage(destination).free:
            raise ValueError("Insufficient disk space to extract the assets ZIP")

        root = None
        for entry in entries:
            parts = entry.orig_filename.removesuffix("/").split("/")
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (
                any(
                    part in {"", ".", ".."}
                    or any(character in part for character in "\\:\0")
                    or PureWindowsPath(part).is_reserved()
                    for part in parts
                )
                or mode not in {0, stat.S_IFREG, stat.S_IFDIR}
                or (root is not None and parts[0] != root)
                or (len(parts) == 1 and not entry.is_dir())
            ):
                raise ValueError("Unsafe path in the assets ZIP")
            root = parts[0]
            target = destination.joinpath(*parts[1:])
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as data, target.open("xb") as file:
                    shutil.copyfileobj(data, file, length=1024 * 1024)


def restore_assets(archive: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new directory for the assets restore")
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "assets"
        staged.mkdir(mode=0o700)
        _extract_assets(archive, staged)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("The assets restore directory already exists")
        staged.rename(destination)

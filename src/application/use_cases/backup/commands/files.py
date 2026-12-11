import os
import tempfile
from pathlib import Path
from uuid import uuid4

from src.core.backup import BackupKind
from src.core.constants import DATETIME_FILE_FORMAT
from src.core.utils.time import datetime_now

from .dump import CreateAssetsDump, CreateDatabaseDump


class BackupFiles:
    def __init__(self, database_dump: CreateDatabaseDump, assets_dump: CreateAssetsDump) -> None:
        self.database_dump = database_dump
        self.assets_dump = assets_dump

    async def create(self, directory: Path, kind: BackupKind) -> Path:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        timestamp = datetime_now().strftime(DATETIME_FILE_FORMAT)
        name = f"{kind.prefix}{timestamp}_{uuid4().hex}{kind.extension}"
        destination = directory / name
        with tempfile.TemporaryDirectory(dir=directory) as work_dir:
            staged = Path(work_dir) / name
            if kind is BackupKind.DATABASE:
                await self.database_dump.system(staged)
            else:
                await self.assets_dump.system(staged.with_suffix(""))
            finished_at = datetime_now().timestamp()
            os.utime(staged, (finished_at, finished_at))
            staged.replace(destination)
        return destination

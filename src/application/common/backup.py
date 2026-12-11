from pathlib import Path
from typing import Protocol

from src.core.backup import BackupKind


class BackupStorage(Protocol):
    def enabled_for(self, kind: BackupKind) -> bool: ...

    async def upload(self, path: Path, kind: BackupKind) -> None: ...

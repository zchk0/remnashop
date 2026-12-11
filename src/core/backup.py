import re
from enum import StrEnum


class BackupKind(StrEnum):
    DATABASE = "database"
    ASSETS = "assets"

    @property
    def prefix(self) -> str:
        return "db_backup_" if self is BackupKind.DATABASE else "assets_backup_"

    @property
    def extension(self) -> str:
        return ".sql" if self is BackupKind.DATABASE else ".zip"

    @property
    def glob(self) -> str:
        return f"{self.prefix}*{self.extension}"

    def matches_filename(self, filename: str) -> bool:
        timestamp = r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}"
        return (
            re.fullmatch(
                rf"{self.prefix}{timestamp}(?:_[0-9a-f]{{32}})?{re.escape(self.extension)}",
                filename,
                flags=re.ASCII,
            )
            is not None
        )

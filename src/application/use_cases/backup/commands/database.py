import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from src.application.common import Interactor, Notifier
from src.application.common.backup import BackupStorage
from src.application.common.dao import SettingsDao
from src.application.common.policy import Permission
from src.application.dto import MediaDescriptorDto, MessagePayloadDto, UserDto
from src.application.dto.settings import BackupSettingsDto
from src.core.backup import BackupKind
from src.core.constants import BACKUP_DIR, DATETIME_FILE_FORMAT, TIMEZONE
from src.core.enums import MediaType, Role
from src.core.utils.time import datetime_now

from .dump import CreateDatabaseDump
from .files import BackupFiles


class AutoBackupDatabase(Interactor[None, None]):
    required_permission = None

    def __init__(
        self,
        settings_dao: SettingsDao,
        notifier: Notifier,
        files: BackupFiles,
        storage: BackupStorage,
    ) -> None:
        self.settings_dao = settings_dao
        self.notifier = notifier
        self.files = files
        self.storage = storage

    async def _execute(self, actor: UserDto, data: None) -> None:
        settings = await self.settings_dao.get()
        if not settings.backup.enabled:
            return

        for kind in BackupKind:
            if kind is BackupKind.DATABASE or self.storage.enabled_for(kind):
                try:
                    await self._backup_if_due(kind, settings.backup)
                except Exception:
                    logger.exception(f"Automatic {kind} backup failed")

    async def _backup_if_due(self, kind: BackupKind, settings: BackupSettingsDto) -> None:
        directory = BACKUP_DIR if kind is BackupKind.DATABASE else BACKUP_DIR / "assets"
        existing = sorted(
            (path.stat().st_mtime, path)
            for path in directory.glob(kind.glob)
            if not path.is_symlink() and path.is_file()
        )
        if existing:
            finished_at = datetime.fromtimestamp(existing[-1][0], TIMEZONE)
            finished_hour = finished_at.replace(minute=0, second=0, microsecond=0)
            if datetime_now() < finished_hour + timedelta(hours=settings.interval_hours):
                return

        final_path = await self.files.create(directory, kind)
        logger.info(f"Automatic {kind} backup created: {final_path.name}")
        if self.storage.enabled_for(kind):
            try:
                await self.storage.upload(final_path, kind)
            except Exception as error:
                logger.warning(f"S3 upload failed for {final_path.name}: {error}")

        if kind is BackupKind.DATABASE and settings.send_to_chat:
            try:
                await self.notifier.notify_admins(
                    payload=MessagePayloadDto(
                        i18n_key="",
                        media=MediaDescriptorDto(
                            kind="fs",
                            value=str(final_path),
                            filename=final_path.name,
                        ),
                        media_type=MediaType.DOCUMENT,
                        delete_after=None,
                        disable_default_markup=True,
                    ),
                    roles=[Role.OWNER, Role.DEV],
                )
            except Exception as error:
                logger.warning(f"Failed to send backup to admins: {error}")

        excess = len(existing) + 1 - max(settings.max_files, 1)
        for _, stale in existing[: max(0, excess)]:
            stale.unlink(missing_ok=True)


class BackupDatabase(Interactor[None, None]):
    required_permission = Permission.SETTINGS_BACKUP

    def __init__(self, notifier: Notifier, create_database_dump: CreateDatabaseDump) -> None:
        self.notifier = notifier
        self.create_database_dump = create_database_dump

    async def _execute(self, actor: UserDto, data: None) -> None:
        await self.notifier.notify_user(actor, i18n_key="ntf-backup.db-started")

        tmp_dir = Path(tempfile.mkdtemp())
        try:
            timestamp = datetime_now().strftime(DATETIME_FILE_FORMAT)
            dump_file = tmp_dir / f"db_backup_{timestamp}.sql"

            await self.create_database_dump.system(dump_file)

            await self.notifier.notify_user(
                user=actor,
                payload=MessagePayloadDto(
                    i18n_key="",
                    media=MediaDescriptorDto(
                        kind="fs",
                        value=str(dump_file),
                        filename=dump_file.name,
                    ),
                    media_type=MediaType.DOCUMENT,
                    delete_after=None,
                    disable_default_markup=False,
                ),
            )
            logger.info(f"{actor.log} Database backup sent: {dump_file.name}")
        except Exception as e:
            logger.exception(f"{actor.log} Failed to create database backup: {e}")
            await self.notifier.notify_user(actor, i18n_key="ntf-backup.error")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

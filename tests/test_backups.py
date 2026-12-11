import os
import zipfile
from argparse import Namespace
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from botocore.exceptions import ClientError
from pydantic import SecretStr

from scripts.backup import _restore
from src.application.dto.settings import BackupSettingsDto
from src.application.use_cases.backup.commands import database, dump, files
from src.core.backup import BackupKind
from src.core.config.backup import BackupS3Config
from src.core.utils.backup_provenance import BackupProvenance, sign_backup, verify_backup
from src.infrastructure.backup_restore import restore_assets, restore_database
from src.infrastructure.backup_s3 import S3BackupError, S3BackupStorage

_CRYPT_KEY = "local-backup-signing-key"


@pytest.fixture
def config(tmp_path: Path) -> SimpleNamespace:
    assets = tmp_path / "assets"
    (assets / "translations" / "ru").mkdir(parents=True)
    (assets / "translations" / "ru" / "custom.ftl").write_text("menu = Meow", encoding="utf-8")
    (assets / "banners").mkdir()
    return SimpleNamespace(
        database=SimpleNamespace(name="remnashop"),
        assets_dir=assets,
        crypt_key=SecretStr(_CRYPT_KEY),
        backup_s3=BackupS3Config(_env_file=None, prefix="remnashop/test"),
    )


def test_backup_signature_detects_foreign_and_damaged_archives(tmp_path: Path) -> None:
    backup = tmp_path / "previous.sql"
    backup.write_bytes(b"SELECT 1;\n")
    assert verify_backup(backup, _CRYPT_KEY) is BackupProvenance.UNSIGNED

    sign_backup(backup, _CRYPT_KEY)
    assert verify_backup(backup, _CRYPT_KEY) is BackupProvenance.NATIVE
    assert verify_backup(backup, "other-deployment") is BackupProvenance.FOREIGN

    contents = backup.read_bytes()
    backup.write_bytes(contents.replace(b"SELECT 1", b"SELECT 2", 1))
    assert verify_backup(backup, _CRYPT_KEY) is BackupProvenance.CORRUPT
    backup.write_bytes(contents[:-1])
    assert verify_backup(backup, _CRYPT_KEY) is BackupProvenance.CORRUPT


async def test_signed_assets_remain_readable_as_zip_and_restore(
    tmp_path: Path, config: SimpleNamespace
) -> None:
    backup_files = files.BackupFiles(dump.CreateDatabaseDump(config), dump.CreateAssetsDump(config))
    backup = await backup_files.create(tmp_path / "backups", BackupKind.ASSETS)

    assert BackupKind.ASSETS.matches_filename(backup.name)
    with zipfile.ZipFile(backup) as source:
        assert source.read("assets/translations/ru/custom.ftl") == b"menu = Meow"
    target = tmp_path / "restored"
    await _restore(
        Namespace(file=backup, s3=None, database=None, assets_dir=target, allow_unsigned=False),
        config,
        S3BackupStorage(config),
    )
    assert (target / "translations" / "ru" / "custom.ftl").read_text("utf-8") == "menu = Meow"
    assert (target / "banners").is_dir()
    with pytest.raises(FileExistsError, match="new directory"):
        restore_assets(backup, target)


@pytest.mark.parametrize("filename", ["assets/../escape", "assets/sub\\escape", "assets/C:/escape"])
def test_unsafe_zip_does_not_publish_an_assets_directory(tmp_path: Path, filename: str) -> None:
    backup = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(backup, "w") as archive:
        archive.writestr("assets/valid.txt", "valid")
        entry = zipfile.ZipInfo("invalid")
        entry.filename = filename
        archive.writestr(entry, "invalid")
    target = tmp_path / "assets"
    with pytest.raises(ValueError, match="Unsafe path"):
        restore_assets(backup, target)
    assert not target.exists()
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("source", ["local", "remote"])
async def test_only_trusted_local_legacy_backups_can_skip_signature(
    tmp_path: Path, config: SimpleNamespace, source: str
) -> None:
    backup = tmp_path / "assets_backup_2026-12-11_15-00-00.zip"
    with zipfile.ZipFile(backup, "w") as archive:
        archive.writestr("assets/custom.ftl", "menu = Legacy")
    target = tmp_path / "restored"
    storage = S3BackupStorage(config)
    args = Namespace(
        file=backup if source == "local" else None,
        s3=f"remnashop/test/{backup.name}" if source == "remote" else None,
        database=None,
        assets_dir=target,
        allow_unsigned=True,
    )
    if source == "remote":
        with pytest.raises(ValueError, match="S3 restore requires a signed archive"):
            await _restore(args, config, storage)
        assert not target.exists()
    else:
        await _restore(args, config, storage)
        assert (target / "custom.ftl").read_text("utf-8") == "menu = Legacy"


@pytest.mark.parametrize("target", ["remnashop", "dbname=remnashop", "postgresql://db/remnashop"])
async def test_database_restore_rejects_live_database_and_connection_strings(
    tmp_path: Path, config: SimpleNamespace, target: str
) -> None:
    with pytest.raises(ValueError, match="separate database|database name"):
        await restore_database(tmp_path / "backup.sql", config.database, target)


@pytest.mark.parametrize(
    ("version", "delete_error", "retry", "warning"),
    [
        (None, None, False, False),
        ("aws-version", None, False, False),
        ("r2-version", "NotImplemented", True, False),
        ("aws-version", "AccessDenied", False, True),
    ],
)
async def test_s3_probe_deletes_only_its_object_and_falls_back_only_for_r2(
    config: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    version: str | None,
    delete_error: str | None,
    retry: bool,
    warning: bool,
) -> None:
    client = SimpleNamespace(
        put_object=AsyncMock(return_value={"VersionId": version} if version else {}),
        delete_object=AsyncMock(),
    )
    if delete_error:
        client.delete_object.side_effect = [
            ClientError({"Error": {"Code": delete_error}}, "DeleteObject"),
            {},
        ]

    @asynccontextmanager
    async def open_client():
        yield client, "test-bucket"

    storage = S3BackupStorage(config)
    monkeypatch.setattr(storage, "_client", open_client)
    cleanup_error = await storage.probe()
    put = client.put_object.await_args.kwargs
    assert put["Bucket"] == "test-bucket"
    key = put["Key"]
    assert key.startswith("remnashop/test/.connection-test-")
    plain_delete = {"Bucket": "test-bucket", "Key": key}
    first_delete = plain_delete | {"VersionId": version} if version else plain_delete
    expected = [call(**first_delete)]
    if retry:
        expected.append(call(**plain_delete))
    assert client.delete_object.await_args_list == expected
    if warning:
        assert delete_error in cleanup_error
        assert key in cleanup_error
    else:
        assert cleanup_error is None


@pytest.mark.parametrize("s3_enabled", [False, True])
async def test_hourly_tick_keeps_its_schedule_and_retains_the_local_backup_on_s3_failure(
    tmp_path: Path, config: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, s3_enabled: bool
) -> None:
    directory = tmp_path / "backups"
    directory.mkdir()
    now = datetime(2026, 12, 11, 15, tzinfo=UTC)
    previous_time = (now - timedelta(hours=24) + timedelta(seconds=30)).timestamp()
    previous_sql = directory / "db_backup_2026-12-10_15-00-30.sql"
    previous_sql.write_text("SELECT 1;", encoding="utf-8")
    os.utime(previous_sql, (previous_time, previous_time))
    unrelated = directory / "manually-saved.sql"
    unrelated.touch()

    async def pg_dump(program, connection, *args):
        assert program == "pg_dump"
        Path(args[-1]).write_text("SELECT 2;\n", encoding="utf-8")

    monkeypatch.setattr(database, "BACKUP_DIR", directory)
    monkeypatch.setattr(database, "datetime_now", lambda: now)
    monkeypatch.setattr(files, "datetime_now", lambda: now)
    monkeypatch.setattr(dump, "run_postgres", pg_dump)
    actual_files = files.BackupFiles(dump.CreateDatabaseDump(config), dump.CreateAssetsDump(config))
    storage = SimpleNamespace(
        enabled_for=Mock(return_value=s3_enabled),
        upload=AsyncMock(side_effect=S3BackupError("S3 request failed: AccessDenied")),
    )
    settings = BackupSettingsDto(enabled=True, interval_hours=24, max_files=1, send_to_chat=True)
    notifier = SimpleNamespace(notify_admins=AsyncMock())
    auto_backup = database.AutoBackupDatabase(
        SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(backup=settings))),
        notifier,
        actual_files,
        storage,
    )
    await auto_backup.system()
    await auto_backup.system()

    archived_sql = list(directory.glob("db_backup_*.sql"))
    assert len(archived_sql) == 1
    assert not previous_sql.exists() and unrelated.exists()
    assert archived_sql[0].read_bytes().startswith(b"SELECT 2;")
    assert verify_backup(archived_sql[0], _CRYPT_KEY) is BackupProvenance.NATIVE
    notifier.notify_admins.assert_awaited_once()
    archived_assets = list((directory / "assets").glob("assets_backup_*.zip"))
    if s3_enabled:
        assert len(archived_assets) == 1
        assert verify_backup(archived_assets[0], _CRYPT_KEY) is BackupProvenance.NATIVE
        assert storage.upload.await_args_list == [
            call(archived_sql[0], BackupKind.DATABASE),
            call(archived_assets[0], BackupKind.ASSETS),
        ]
    else:
        assert not archived_assets
        storage.upload.assert_not_awaited()

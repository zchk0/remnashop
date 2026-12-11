"""Operator commands for local and S3 backups."""

import argparse
import asyncio
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from pydantic import ValidationError

from src.application.use_cases.backup.commands.dump import CreateAssetsDump, CreateDatabaseDump
from src.application.use_cases.backup.commands.files import BackupFiles
from src.core.backup import BackupKind
from src.core.config import AppConfig
from src.core.constants import BACKUP_DIR
from src.core.utils.backup_provenance import BackupProvenance, verify_backup
from src.infrastructure.backup_restore import restore_assets, restore_database
from src.infrastructure.backup_s3 import S3BackupStorage


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe", help="Write and remove a uniquely named S3 test object")
    listing = commands.add_parser("list", help="List backups in the configured S3 prefix")
    listing.add_argument("kind", type=BackupKind, choices=list(BackupKind))
    create = commands.add_parser("create", help="Create a signed backup in the manual directory")
    create.add_argument("kind", type=BackupKind, choices=list(BackupKind))
    create.add_argument("--upload", action="store_true", help="Also upload the backup to S3")
    verify = commands.add_parser("verify", help="Check the signature of a local backup")
    verify.add_argument("file", type=Path)

    restore = commands.add_parser("restore", help="Restore into a separate database or directory")
    source = restore.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="Local SQL or ZIP backup")
    source.add_argument("--s3", metavar="KEY", help="S3 key shown by the list command")
    target = restore.add_mutually_exclusive_group(required=True)
    target.add_argument("--database", help="Name of an existing empty database")
    target.add_argument("--assets-dir", type=Path, help="Path to a new directory for assets")
    restore.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="Accept a trusted local SQL or ZIP backup made before signatures were added",
    )
    return parser.parse_args()


async def _restore(args: argparse.Namespace, config: AppConfig, storage: S3BackupStorage) -> None:
    kind = BackupKind.DATABASE if args.database is not None else BackupKind.ASSETS
    if args.s3 and (args.allow_unsigned or storage.kind_for_key(args.s3) is not kind):
        raise ValueError("S3 restore requires a signed archive of the matching backup type")
    if args.file and (not args.file.is_file() or args.file.suffix.lower() != kind.extension):
        raise ValueError(f"Choose an existing {kind.extension} backup for the selected target")
    if args.assets_dir and args.assets_dir.resolve().is_relative_to(config.assets_dir.resolve()):
        raise ValueError("Choose a restore directory outside the active assets directory")

    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / f"backup{kind.extension}"
        if args.s3:
            await storage.download(args.s3, archive)
        else:
            # Verify and apply the same private snapshot of the input file.
            shutil.copyfile(args.file, archive)
        provenance = verify_backup(archive, config.crypt_key.get_secret_value())
        trusted_legacy = (
            args.file and args.allow_unsigned and provenance is BackupProvenance.UNSIGNED
        )
        if provenance is not BackupProvenance.NATIVE and not trusted_legacy:
            raise ValueError(f"Backup signature check failed: {provenance.value}")
        if args.database is not None:
            await restore_database(archive, config.database, args.database)
        else:
            restore_assets(archive, args.assets_dir)


async def _run(args: argparse.Namespace) -> int:
    config = AppConfig.get()
    storage = S3BackupStorage(config)
    match args.command:
        case "probe":
            cleanup_error = await storage.probe()
            print("S3 write test succeeded.")  # noqa: T201
            if cleanup_error:
                print(f"Test object cleanup failed: {cleanup_error}", file=sys.stderr)  # noqa: T201
                return 1
        case "list":
            for backup in await storage.list(args.kind):
                print(f"{backup.modified_at.isoformat()}\t{backup.size}\t{backup.key}")  # noqa: T201
        case "create":
            if args.upload and not storage.enabled_for(args.kind):
                raise ValueError(f"S3 uploads for {args.kind} backups are disabled")
            files = BackupFiles(CreateDatabaseDump(config), CreateAssetsDump(config))
            path = await files.create(BACKUP_DIR / "manual", args.kind)
            print(path, flush=True)  # noqa: T201
            if args.upload:
                await storage.upload(path, args.kind)
                print(f"Uploaded {path.name} to S3.")  # noqa: T201
        case "verify":
            provenance = verify_backup(args.file, config.crypt_key.get_secret_value())
            print(provenance.value)  # noqa: T201
            return 0 if provenance is BackupProvenance.NATIVE else 1
        case "restore":
            await _restore(args, config, storage)
            print("Restore complete.")  # noqa: T201
    return 0


def main() -> int:
    args = _arguments()
    try:
        return asyncio.run(_run(args))
    except ValidationError as error:
        print(error.json(include_input=False), file=sys.stderr)  # noqa: T201
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        print(error, file=sys.stderr)  # noqa: T201
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

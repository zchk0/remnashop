import asyncio
import re
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from botocore.exceptions import (  # type: ignore[import-untyped]
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
    SSLError,
)

from src.core.backup import BackupKind
from src.core.config import AppConfig

_TRANSFER_TIMEOUT = 45 * 60
_PART_SIZE = 16 * 1024 * 1024
_DOWNLOAD_CHUNK = 1024 * 1024
_MAX_PARTS = 10_000
_MAX_LIST_PAGES = 100
_ERROR_CODE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_PREFIX_COMPONENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


class S3BackupError(RuntimeError):
    """A message safe to log or print without credentials or signed URLs."""


@dataclass(frozen=True)
class S3Backup:
    key: str
    size: int
    modified_at: datetime


def _failure_reason(error: Exception) -> str:
    if isinstance(error, (TimeoutError, ConnectTimeoutError, ReadTimeoutError)):
        return "S3 request timed out"
    if isinstance(error, SSLError):
        return "S3 endpoint TLS certificate validation failed"
    if isinstance(error, EndpointConnectionError):
        return "Could not reach the S3 endpoint"
    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", ""))
        detail = code if _ERROR_CODE.fullmatch(code) else "provider error"
        return f"S3 request failed: {detail}"
    return f"S3 request failed: {type(error).__name__}"


class S3BackupStorage:
    def __init__(self, config: AppConfig) -> None:
        self.settings = config.backup_s3

    def enabled_for(self, kind: BackupKind) -> bool:
        selected = self.settings.database if kind is BackupKind.DATABASE else self.settings.assets
        return self.settings.enabled and selected

    def _prefix(self) -> str:
        prefix = self.settings.prefix.strip("/")
        if not all(_PREFIX_COMPONENT.fullmatch(part) for part in prefix.split("/")):
            raise S3BackupError("Invalid S3 backup prefix")
        return f"{prefix}/"

    def kind_for_key(self, key: str) -> BackupKind:
        prefix = self._prefix()
        if key.startswith(prefix):
            name = key.removeprefix(prefix)
            for kind in BackupKind:
                if kind.matches_filename(name):
                    return kind
        raise S3BackupError("Invalid S3 key for the configured backup prefix")

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[tuple[Any, str]]:
        settings = self.settings
        if not (
            settings.bucket
            and settings.endpoint
            and settings.region
            and settings.access_key
            and settings.secret_key
        ):
            raise S3BackupError("S3 connection settings are incomplete")

        # Keep the SDK out of processes that never access S3.
        from aiobotocore.config import AioConfig  # type: ignore[import-untyped]  # noqa: PLC0415
        from aiobotocore.session import get_session  # type: ignore[import-untyped]  # noqa: PLC0415

        try:
            endpoint = urlsplit(settings.endpoint)
            if (
                endpoint.scheme not in {"http", "https"}
                or not endpoint.hostname
                or endpoint.username is not None
                or endpoint.query
                or endpoint.fragment
            ):
                raise S3BackupError("Invalid S3 endpoint URL")
            client_config = AioConfig(
                signature_version="s3v4",
                s3={"addressing_style": settings.addressing_style},
                connect_timeout=10,
                read_timeout=60,
                retries={"mode": "standard", "total_max_attempts": 3},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            )
            async with get_session().create_client(
                "s3",
                endpoint_url=settings.endpoint,
                region_name=settings.region,
                aws_access_key_id=settings.access_key.get_secret_value(),
                aws_secret_access_key=settings.secret_key.get_secret_value(),
                config=client_config,
            ) as client:
                yield client, settings.bucket
        except S3BackupError:
            raise
        except Exception as error:
            raise S3BackupError(_failure_reason(error)) from None

    async def probe(self) -> str | None:
        key = f"{self._prefix()}.connection-test-{uuid4().hex}"
        async with self._client() as (client, bucket):
            async with asyncio.timeout(15):
                result = await client.put_object(
                    Bucket=bucket, Key=key, Body=b"Remnashop S3 write test"
                )
            try:
                async with asyncio.timeout(5):
                    await _delete_probe_object(client, bucket, key, result.get("VersionId"))
            except Exception as error:
                return f"{_failure_reason(error)} ({key})"
        return None

    async def upload(self, path: Path, kind: BackupKind) -> None:
        if not self.enabled_for(kind):
            raise S3BackupError(f"S3 uploads for {kind} backups are disabled")
        if not kind.matches_filename(path.name):
            raise S3BackupError("Invalid backup filename")
        size = path.stat().st_size
        if size <= 0:
            raise S3BackupError("The backup archive is empty")
        key = f"{self._prefix()}{path.name}"
        async with self._client() as (client, bucket), asyncio.timeout(_TRANSFER_TIMEOUT):
            if size <= _PART_SIZE:
                body = await asyncio.to_thread(_read_part, path, 0, size)
                await client.put_object(Bucket=bucket, Key=key, Body=body)
            else:
                await _upload_multipart(client, bucket, key, path, size)

    async def list(self, kind: BackupKind) -> list[S3Backup]:
        prefix = self._prefix()
        result: list[S3Backup] = []
        async with self._client() as (client, bucket), asyncio.timeout(30):
            pages = client.get_paginator("list_objects_v2").paginate(
                Bucket=bucket, Prefix=f"{prefix}{kind.prefix}"
            )
            count = 0
            async for page in pages:
                count += 1
                if count > _MAX_LIST_PAGES:
                    raise S3BackupError("Too many S3 backup objects to list")
                for entry in page.get("Contents", []):
                    key = entry["Key"]
                    if (
                        key.startswith(prefix)
                        and kind.matches_filename(key.removeprefix(prefix))
                        and entry["Size"] > 0
                    ):
                        result.append(S3Backup(key, entry["Size"], entry["LastModified"]))
        return sorted(result, key=lambda backup: (backup.modified_at, backup.key), reverse=True)

    async def download(self, key: str, destination: Path) -> None:
        self.kind_for_key(key)
        async with self._client() as (client, bucket), asyncio.timeout(_TRANSFER_TIMEOUT):
            response = await client.get_object(Bucket=bucket, Key=key)
            body = response["Body"]
            async with body:
                remaining = response["ContentLength"]
                if remaining <= 0 or remaining > shutil.disk_usage(destination.parent).free:
                    raise S3BackupError("Empty remote backup or insufficient local disk space")
                with destination.open("xb") as file:
                    while remaining:
                        chunk = await body.read(min(_DOWNLOAD_CHUNK, remaining))
                        if not chunk:
                            raise S3BackupError("The S3 download was incomplete")
                        file.write(chunk)
                        remaining -= len(chunk)


async def _delete_probe_object(client: Any, bucket: str, key: str, version: str | None) -> None:
    if version:
        try:
            await client.delete_object(Bucket=bucket, Key=key, VersionId=version)
            return
        except ClientError as error:
            # R2 may send a VersionId on write and reject a versioned delete.
            if error.response.get("Error", {}).get("Code") != "NotImplemented":
                raise
    await client.delete_object(Bucket=bucket, Key=key)


def _read_part(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as file:
        file.seek(offset)
        body = file.read(length)
    if len(body) != length:
        raise OSError("Backup archive size changed during upload")
    return body


async def _upload_multipart(client: Any, bucket: str, key: str, path: Path, size: int) -> None:
    chunk_size = max(_PART_SIZE, (size + _MAX_PARTS - 1) // _MAX_PARTS)
    upload = await client.create_multipart_upload(Bucket=bucket, Key=key)
    upload_id = upload["UploadId"]
    parts = []
    try:
        for number, offset in enumerate(range(0, size, chunk_size), start=1):
            body = await asyncio.to_thread(_read_part, path, offset, min(chunk_size, size - offset))
            part = await client.upload_part(
                Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=body
            )
            parts.append({"PartNumber": number, "ETag": part["ETag"]})
        await client.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
        )
    except (Exception, asyncio.CancelledError):
        with suppress(Exception):
            async with asyncio.timeout(15):
                await client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        raise

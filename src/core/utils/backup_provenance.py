import hashlib
import hmac
import re
from enum import StrEnum, auto
from pathlib import Path

# Compatible with the upstream provenance trailer. It authenticates the
# archive's contents without changing the SQL or ZIP readers.
_MARKER = b"\n-- remnashop-backup-provenance v1 "
_TRAILER = re.compile(rb"([0-9a-f]{64}) ([0-9a-f]{64})\n")
_CHUNK_SIZE = 1024 * 1024


class BackupProvenance(StrEnum):
    NATIVE = auto()
    UNSIGNED = auto()
    FOREIGN = auto()
    CORRUPT = auto()


def _digest(path: Path, crypt_key: str, size: int) -> tuple[bytes, bytes]:
    secret = hashlib.sha256(f"remnashop:backup-provenance:{crypt_key}".encode()).digest()
    checksum = hashlib.sha256()
    signature = hmac.new(secret, digestmod=hashlib.sha256)
    with path.open("rb") as stream:
        while size:
            data = stream.read(min(size, _CHUNK_SIZE))
            if not data:
                raise OSError("Backup archive size changed while reading")
            checksum.update(data)
            signature.update(data)
            size -= len(data)
    return checksum.hexdigest().encode(), signature.hexdigest().encode()


def sign_backup(path: Path, crypt_key: str) -> None:
    size = path.stat().st_size
    if not size:
        raise ValueError("The backup archive is empty")
    checksum, signature = _digest(path, crypt_key, size)
    with path.open("ab") as stream:
        stream.write(_MARKER + checksum + b" " + signature + b"\n")


def verify_backup(path: Path, crypt_key: str) -> BackupProvenance:
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        start = stream.seek(max(0, size - 4096))
        tail = stream.read()
    marker = tail.rfind(_MARKER)
    if marker == -1:
        return BackupProvenance.UNSIGNED
    trailer = _TRAILER.fullmatch(tail[marker + len(_MARKER) :])
    if trailer is None:
        return BackupProvenance.CORRUPT

    checksum, signature = _digest(path, crypt_key, start + marker)
    if not hmac.compare_digest(checksum, trailer[1]):
        return BackupProvenance.CORRUPT
    if not hmac.compare_digest(signature, trailer[2]):
        return BackupProvenance.FOREIGN
    return BackupProvenance.NATIVE

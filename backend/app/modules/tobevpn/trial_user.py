"""The panel user of a device that hasn't signed in: its name and the notes kept on it."""

from hashlib import sha256
from typing import Final, Optional

_DEVICE_KEY: Final[str] = "device_id"
_TRAFFIC_FLAG_KEY: Final[str] = "created_with_saved_anon_traffic"
_TRAFFIC_BYTES_KEY: Final[str] = "saved_anon_traffic_bytes"


def trial_username(device_id: str) -> str:
    return f"app_{sha256(device_id.encode()).hexdigest()[:32]}"


def _entry(line: str) -> tuple[str, str]:
    key, _, value = line.partition(":")
    return key.strip().lower(), value.strip()


def with_device_notes(description: Optional[str], device_id: str, saved_traffic: int) -> str:
    """The old device service finds a user by these lines after its owner signs in."""
    lines = (description or "").strip().splitlines()
    if device_id and (_DEVICE_KEY, device_id.strip()) not in map(_entry, lines):
        lines.append(f"{_DEVICE_KEY}: {device_id}")
    if saved_traffic > 0:
        stale = (_TRAFFIC_FLAG_KEY, _TRAFFIC_BYTES_KEY)
        lines = [line for line in lines if _entry(line)[0] not in stale]
        lines += [f"{_TRAFFIC_FLAG_KEY}: true", f"{_TRAFFIC_BYTES_KEY}: {saved_traffic}"]
    return "\n".join(lines)

"""Create a new private environment template without reading legacy credentials."""

import os
import secrets
from pathlib import Path


def prepare(destination):
    template = Path(__file__).with_name(".env.example").read_text(encoding="utf-8")
    for field in (
        "APP_JWT_SECRET",
        "DEVICE_BRIDGE_KEY",
        "DATABASE_PASSWORD",
        "REDIS_PASSWORD",
    ):
        template = template.replace(
            f"\n{field}=\n", f"\n{field}={secrets.token_hex(32)}\n"
        )
    fd = os.open(destination, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
        output.write(template)


if __name__ == "__main__":
    prepare(Path.cwd() / ".env")
    print("Created .env. Fill the remaining fields before running compose config -q.")

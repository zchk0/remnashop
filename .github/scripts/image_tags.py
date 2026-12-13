"""Build tags for the combined API/Telegram image from the checked-out Git ref."""

import os
import re
from datetime import UTC, datetime


def image_tags(channel: str, ref: str, short_sha: str) -> list[str]:
    if channel == "dev" and ref == "dev":
        names = ["dev", f"dev-{short_sha}"]
    elif channel == "manual" and ref == "main":
        names = ["main", "latest"]
    elif channel in ("preview", "stable"):
        if (
            not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,118}", ref)
            or ref in {"latest", "main", "dev"}
            or ref.startswith("dev-")
            or ref.endswith("-telegram")
        ):
            raise ValueError(f"Invalid or reserved Docker release tag {ref!r}")
        names = [ref]
        if channel == "stable":
            names.append("latest")
    else:
        raise ValueError("Unexpected build channel or ref")
    # Both names point at a single manifest until the split into separate services.
    return names + [f"{name}-telegram" for name in names]


if __name__ == "__main__":
    image = "ghcr.io/" + os.environ["GITHUB_REPOSITORY"].lower()
    short_sha = os.environ["GITHUB_SHA"][:7]
    tags = image_tags(os.environ["CHANNEL"], os.environ["GITHUB_REF_NAME"], short_sha)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"short_sha={short_sha}\n")
        output.write(f"build_time={datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}\n")
        output.write(f"image={image}\n")
        output.write("tags<<END_TAGS\n")
        for tag in tags:
            output.write(f"{image}:{tag}\n")
        output.write("END_TAGS\n")

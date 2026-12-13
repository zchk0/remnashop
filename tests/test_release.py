from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/image_tags.py"
image_tags = run_path(str(SCRIPT))["image_tags"]


@pytest.mark.parametrize(
    ("channel", "ref", "names"),
    [
        ("stable", "v0.10.40-zchk0", ["v0.10.40-zchk0", "latest"]),
        ("preview", "v1.0.0-rc.2", ["v1.0.0-rc.2"]),
        ("dev", "dev", ["dev", "dev-0123456"]),
        ("manual", "main", ["main", "latest"]),
    ],
)
def test_manifest_aliases(channel, ref, names):
    tags = image_tags(channel, ref, "0123456")
    assert tags == names + [f"{tag}-telegram" for tag in names]


@pytest.mark.parametrize(
    "ref",
    ["dev", "latest", "main", "dev-build", "v1-telegram", "unsafe/ref", "v1\nlatest", "x" * 120],
)
def test_release_cannot_overwrite_reserved_tags(ref):
    with pytest.raises(ValueError):
        image_tags("preview", ref, "0123456")


def test_metadata_is_bound_to_fork_and_commit(tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_REPOSITORY", "Example/Fork")
    monkeypatch.setenv("GITHUB_SHA", "1234567890abcdef")
    monkeypatch.setenv("GITHUB_REF_NAME", "v1")
    monkeypatch.setenv("CHANNEL", "preview")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    run_path(str(SCRIPT), run_name="__main__")
    data = output.read_text("utf8").splitlines()
    assert "short_sha=1234567" in data
    assert "image=ghcr.io/example/fork" in data
    assert data[-4:] == [
        "tags<<END_TAGS",
        "ghcr.io/example/fork:v1",
        "ghcr.io/example/fork:v1-telegram",
        "END_TAGS",
    ]

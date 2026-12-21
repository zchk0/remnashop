"""Private recovery bundle. Local image rehearsal or a frozen 0075 capture. Never starts the shop."""

import argparse
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import rehearse as lab
import stage
from check_rollback import require_unchanged, state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
import migrate_env  # noqa: E402
import check_legacy  # noqa: E402
from prepare_env import validate_legacy_key  # noqa: E402

DB = "remnashop-db"
CACHE = "remnashop-redis"
PROD_DB = "sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a"
PROD_CACHE = "sha256:ae04a5023e8dcdcf6aee74542ca38e1e55769bad888e7b2fb99c232b6a63b21a"
LOCAL = {
    "api": "rs532-api:check",
    "telegram": "remnashop-fork-telegram:5.3.1",
    "tobevpn": "rs532-device:check",
    "legacy": "remnashop-migration-fork:0075",
}
TAG = "remnashop-recovery:"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, content):
    with path.open("xb") as stream:
        stream.write(content)


def record(path, data):
    write(path, json.dumps(data, sort_keys=True, indent=2).encode())


def seal(folder, kind):
    sums = {
        p.relative_to(folder).as_posix(): sha(p)
        for p in folder.rglob("*")
        if p.is_file()
    }
    record(folder / "manifest.json", {"kind": kind, "files": sums})
    verify(folder)
    print("Manifest SHA256:", sha(folder / "manifest.json"))


def verify(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    files = manifest["files"]
    required = {
        "images.tar",
        "0075.json",
        "1069.json",
        "images.json",
        "deploy/shop.conf",
        "docker-compose.prod.internal.yml",
        "docker-compose.prod.external.yml",
    }
    if manifest["kind"] == "frozen":
        required.update(
            {
                "0075.dump",
                "1069.dump",
                "source.tar.gz",
                "valkey.tar",
                "sessions.json",
                "0075.state",
                "1069.state",
                "target.env",
            }
        )
    elif manifest["kind"] != "local":
        raise ValueError("Invalid bundle type")
    if not required <= files.keys():
        raise ValueError("Incomplete bundle")
    for name, digest in files.items():
        path = folder / name
        if (
            not path.resolve().is_relative_to(folder.resolve())
            or path.is_symlink()
            or sha(path) != digest
        ):
            raise ValueError(f"Bundle mismatch: {name}")
    if manifest["kind"] == "frozen":
        with tarfile.open(folder / "source.tar.gz", "r:gz") as source:
            entry = source.getmember("remnashop/.env")
            if not entry.isfile():
                raise ValueError("Missing legacy .env")
            validate_legacy_key(source.extractfile(entry).read())
    with tarfile.open(folder / "images.tar", "r:") as archive:
        rows = json.load(archive.extractfile("manifest.json"))
        tags = {tag for row in rows for tag in row["RepoTags"] or []}
        for row in rows:
            if not row["Layers"] or not all(
                archive.getmember(n).isfile() for n in [row["Config"], *row["Layers"]]
            ):
                raise ValueError("Missing image layer")
        for rev, services in json.loads((folder / "images.json").read_bytes()).items():
            overlay = json.loads((folder / f"{rev}.json").read_bytes())
            if overlay != override(services) or any(
                entry["image"] not in tags for entry in overlay["services"].values()
            ):
                raise ValueError("Missing image binding")
    return manifest["kind"]


def override(images):
    return {
        "services": {
            service: {"image": TAG + image.split(":")[1], "pull_policy": "never"}
            for service, image in images.items()
        }
    }


def image_id(ref):
    value = lab.docker("image", "inspect", "--format", "{{.Id}}", ref).decode().strip()
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        raise ValueError("Unknown image ID")
    return value


def images(folder, legacy, planned):
    for name in (
        "docker-compose.prod.internal.yml",
        "docker-compose.prod.external.yml",
        "deploy/shop.conf",
        "deploy/.env.example",
        "deploy/private.yml",
        "deploy/Caddyfile.zchk",
        "docker-compose.caddy.yml",
        "deploy/check_legacy.py",
    ):
        (folder / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, folder / name)
    sets = {"0075": legacy, "1069": planned}
    record(folder / "images.json", sets)
    tags = []
    for rev, services in sets.items():
        record(folder / f"{rev}.json", override(services))
        for image in sorted(set(services.values())):
            tag = TAG + image.split(":")[1]
            if tag in tags:
                continue
            lab.docker("image", "tag", image, tag)
            if image_id(tag) != image:
                raise RuntimeError("Image tag differs")
            tags.append(tag)
    subprocess.run(
        ["docker", "image", "save", "-o", str(folder / "images.tar"), *tags],
        check=True,
        timeout=1200,
    )


def local(folder):
    ids = {k: image_id(v) for k, v in LOCAL.items()}
    if ids["legacy"] not in check_legacy.IMAGES.values():
        raise ValueError("Unexpected local legacy image")
    old = {service: ids["legacy"] for service in check_legacy.APPS}
    old.update({DB: image_id("postgres:17"), CACHE: image_id("valkey/valkey:9-alpine")})
    new = {
        service: ids["api"]
        for service in ("api", "admin-api", "worker", "scheduler", "migrate")
    }
    new.update(
        {
            "telegram": ids["telegram"],
            "tobevpn": ids["tobevpn"],
            "device-init": ids["tobevpn"],
            "rs121-db": old[DB],
            "rs121-cache": old[CACHE],
            "gateway": image_id("nginx:stable-alpine"),
        }
    )
    for variant in ("internal", "external"):
        shutil.copyfile(
            ROOT.parent / "remnashop" / f"docker-compose.prod.{variant}.yml",
            folder / f"0075.{variant}.yml",
        )
    images(folder, old, new)
    seal(folder, "local")


def fingerprint(rows):
    return {k.decode(): v.decode() for k, v in rows.items()}


def cold():
    inventory = check_legacy.check(frozen=True)
    if inventory[DB][1] != PROD_DB or inventory[CACHE][1] != PROD_CACHE:
        raise RuntimeError("Review updated database or cache images")
    db = inventory[DB][0]
    lab.require_schema(db, "0075", 37)
    if (
        lab.sql(
            db,
            b"SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()",
        ).strip()
        != b"0"
    ):
        raise RuntimeError("Other database clients still connected")
    return inventory


def source_archive(folder):
    root = Path.cwd()
    if not (root / ".env").is_file() or not (root / "assets").is_dir():
        raise ValueError("Missing shop files")
    entries = [
        p
        for p in root.iterdir()
        if p.name not in {"logs", "backups", ".git", ".venv", "__pycache__"}
    ]
    if not any(
        p.name
        in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
        for p in entries
    ):
        raise ValueError("Missing legacy Compose")

    def regular(member):
        if not (member.isfile() or member.isdir()):
            raise ValueError("Unsupported backup entry")
        return member

    with tarfile.open(folder / "source.tar.gz", "x:gz") as archive:
        for path in entries:
            archive.add(path, arcname="remnashop/" + path.name, filter=regular)
    return lab.asset_rows(io.BytesIO((folder / "source.tar.gz").read_bytes()))


def working_settings(source, target):
    fields = (
        "APP_CRYPT_KEY",
        "BOT_TOKEN",
        "BOT_SECRET_TOKEN",
        "BOT_OWNER_ID",
        "BOT_SUPPORT_URL",
        "BOT_SUPPORT_USERNAME",
    )
    expected = migrate_env.settings(source)
    values = migrate_env.read_fields(target, fields)
    if any(values[k] != expected[k] for k in fields):
        raise ValueError("Prepared environment differs from the frozen shop")
    return values


def capture(folder, variant, with_settings=False):
    validate_legacy_key(Path(".env").read_bytes())
    inventory = cold()
    db = inventory[DB][0]
    old = {name: info[1] for name, info in inventory.items()}
    for value in set(old.values()):
        if image_id(value) != value:
            raise RuntimeError("Running image differs from local image")
    config = ROOT / f"docker-compose.prod.{variant}.yml"
    env = ROOT / ".env"
    clean = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "HOME", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")
    }
    model = json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                str(env),
                "-f",
                str(config),
                "--profile",
                "admin-api",
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=clean,
        )
    )
    refs = {name: v["image"] for name, v in model["services"].items()}
    if not re.fullmatch(
        r"ghcr.io/zchk0/remnashop:v1\.[0-9]+\.[0-9]+[-.a-zA-Z0-9]*", refs["api"]
    ):
        raise ValueError("Expected versioned fork release")
    new = {name: image_id(ref) for name, ref in refs.items()}
    if new["rs121-db"] != old[DB] or new["rs121-cache"] != old[CACHE]:
        raise RuntimeError("Review mismatched local infrastructure tags")
    # Keep secrets and recovery artifacts outside both checkouts.
    write(folder / "target.env", env.read_bytes())
    settings = working_settings(Path(".env"), env) if with_settings else None
    original = state(db)
    record(folder / "0075.state", fingerprint(original))
    write(folder / "0075.dump", stage.dump(db))
    media = source_archive(folder)
    with (folder / "valkey.tar").open("xb") as stream:
        subprocess.run(
            ["docker", "cp", inventory[CACHE][0] + ":/data/.", "-"],
            stdout=stream,
            check=True,
        )
    with tarfile.open(folder / "valkey.tar") as archive:
        if not any(m.isfile() and m.size for m in archive):
            raise RuntimeError("No persistent cache data")
    images(folder, old, new)
    require_unchanged(inventory, cold())
    require_unchanged(original, state(db))
    lab.IMAGE = new["migrate"]
    prepared, final, counts = stage.stage(
        (folder / "0075.dump").read_bytes(),
        media,
        original,
        settings=settings,
        device_image=old["remnashop"],
    )
    write(folder / "1069.dump", prepared)
    record(folder / "1069.state", fingerprint(final))
    record(folder / "sessions.json", counts)
    require_unchanged(inventory, cold())
    require_unchanged(original, state(db))
    if (
        any(image_id(ref) != new[k] for k, ref in refs.items())
        or env.read_bytes() != (folder / "target.env").read_bytes()
    ):
        raise RuntimeError("Target changed during capture")
    seal(folder, "frozen")


def install(folder):
    # Resolve only the dedicated new project. Never accept a caller-provided database.
    ids = lab.docker(
        "ps", "-q", "--filter", "label=com.docker.compose.project=remnashop-121"
    ).splitlines()
    if len(ids) != 1:
        raise RuntimeError("Start only rs121-db in remnashop-121")
    container = ids[0].decode()
    identity = (
        lab.docker(
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}}',
            container,
        )
        .decode()
        .split()
    )
    if identity != ["rs121-db", PROD_DB]:
        raise RuntimeError("Wrong service or database image")
    expected = {
        k.encode(): v.encode()
        for k, v in json.loads((folder / "1069.state").read_bytes()).items()
    }
    stage.install_empty(container, (folder / "1069.dump").read_bytes(), expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("local", "capture", "verify", "install-empty")
    )
    parser.add_argument("folder", type=Path)
    parser.add_argument("--variant", choices=("internal", "external"))
    parser.add_argument("--working-settings", action="store_true")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    if args.working_settings and args.action != "capture":
        parser.error("--working-settings requires capture")
    logging.basicConfig(level=logging.INFO)
    folder = args.folder.resolve()
    if args.action in ("verify", "install-empty"):
        if not args.sha256 or sha(folder / "manifest.json") != args.sha256:
            raise SystemExit("Supply the saved manifest SHA256")
        kind = verify(folder)
        print("Verified", kind)
        if args.action == "install-empty":
            if kind != "frozen":
                raise SystemExit("Local image kit has no production data")
            install(folder)
        return
    if args.action == "capture":
        if (
            sys.platform != "linux"
            or not args.variant
            or any(folder.is_relative_to(p) for p in (ROOT, Path.cwd().resolve()))
        ):
            raise SystemExit(
                "Capture requires Linux, --variant and a new private directory outside the shops"
            )
    os.umask(0o077)
    folder.mkdir(mode=0o700, exist_ok=False)
    if args.action == "local":
        local(folder)
    else:
        capture(folder, args.variant, args.working_settings)


if __name__ == "__main__":
    main()

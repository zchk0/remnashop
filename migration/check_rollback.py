"""Rehearse both recovery points in disposable databases. Never contact providers."""

import argparse
import hashlib
import io
import json
import logging
import tarfile
from pathlib import Path

import rehearse as lab
from check_tobevpn import isolated_services


def files(archive: Path) -> bytes:
    # Verify the original directory backup without extracting secrets into the workspace.
    with archive.open("rb") as stream:
        stamp = lab.SNAPSHOTS[hashlib.file_digest(stream, "sha256").hexdigest()]
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as outer:
            member = outer.extractfile(f"bot_dir_{stamp}.tar.gz")
            if not member:
                raise ValueError("Missing shop directory")
            payload = io.BytesIO(member.read())
    with tarfile.open(fileobj=payload) as inner:
        selected = {}
        for item in inner:
            name = item.name.removeprefix("remnashop/")
            if item.isdir() or not (
                name.startswith(("assets/", "scripts/"))
                or name in (".env", "docker-compose.yml")
                or ("/" not in name and name.endswith(".json"))
            ):
                continue
            if (
                not item.isfile()
                or name in selected
                or ".." in name.split("/")
                or name.startswith("/")
            ):
                raise ValueError("Unsafe recovery entry")
            handle = inner.extractfile(item)
            if not handle:
                raise ValueError("Missing recovery entry")
            selected[name] = handle.read()
    if not selected.get("docker-compose.yml") or not any(
        line.startswith(b"APP_CRYPT_KEY=") and line.split(b"=", 1)[1].strip()
        for line in selected[".env"].splitlines()
    ):
        raise ValueError("Missing configuration")
    keys = [
        json.loads(data)
        for name, data in selected.items()
        if name.endswith(".json") and "/" not in name
    ]
    if len(keys) != 1 or not keys[0].get("private_key"):
        raise ValueError("Missing service key")
    assets = sum(name.startswith("assets/") for name in selected)
    if assets != 30:
        raise ValueError("Unexpected asset set")
    lab.LOG.info("Read configuration, service key, Compose and %d assets in memory", assets)
    return selected[".env"]


def state(container: str) -> dict[bytes, bytes]:
    result = {}
    for row in lab.sql(container, lab.sql_file("fingerprint.sql")).splitlines():
        kind, name, metrics = row.split(b"|", 2)
        result[kind + b" " + name] = metrics
    return result


def restore(container: str, revision: str, expected: dict[bytes, bytes]) -> None:
    dump = lab.docker("exec", container, "pg_dump", "-Fc", "-U", "remnashop", "remnashop")
    with lab.database("rollback") as fresh:
        lab.docker(
            "exec",
            "-i",
            fresh,
            "pg_restore",
            "--single-transaction",
            "--exit-on-error",
            "-U",
            "remnashop",
            "-d",
            "remnashop",
            data=dump,
        )
        lab.require_schema(fresh, revision, 37 if revision == "0075" else 72)
        if state(fresh) != expected:
            raise RuntimeError("Recovered state differs")
    lab.LOG.info(
        "Restored %s including %d table and sequence fingerprints", revision, len(expected)
    )


def require_unchanged(before, after):
    if not before or before != after:
        raise RuntimeError("Rollback blocked until new writes are reconciled")


def run(archive: Path) -> None:
    body = lab.shop_section(archive)
    files(archive)
    from pilot import build_devices

    build_devices()
    with lab.database("source") as source, lab.database("target") as target:
        lab.prepare_pair(source, target, body)
        original = state(source)
        restore(source, "0075", original)
        lab.import_catalog(source, target, False)
        digest = lab.import_data(source, target, archive, False)
        lab.reconcile(source, target, digest)
        with isolated_services(target) as (_, options):
            lab.docker(
                "run",
                "--rm",
                *options,
                "remnashop-migration-fork:0075",
                "python",
                "-c",
                "import asyncio; from pilot_tobevpn.app import AppConfig, install; "
                "asyncio.run(install(AppConfig.get()))",
            )
        before = state(target)
        if b"table tobevpn.device_sessions" not in before:
            raise RuntimeError("Missing device session fingerprints")
        require_unchanged(before, state(target))
        # A committed change with identical row counts must block a blind fallback.
        lab.sql(
            target,
            b"""UPDATE transactions SET updated_at=updated_at+interval '1 second'
            WHERE id=(SELECT min(id) FROM transactions WHERE status='PAID');""",
        )
        after = state(target)
        if {k for k in before if before[k] != after[k]} != {b"table public.transactions"}:
            raise RuntimeError("Payment change was not isolated")
        try:
            require_unchanged(before, after)
        except RuntimeError:
            lab.LOG.info("Blind fallback blocked after payment change")
        else:
            raise RuntimeError("Unsafe fallback")
        restore(target, "1069", after)
        require_unchanged(original, state(source))
        lab.LOG.info("Original database unchanged")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    run(parser.parse_args().archive)

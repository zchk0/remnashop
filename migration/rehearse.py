"""Rehearse the audited 0075 snapshot in disposable, network-isolated PostgreSQL clusters."""

import argparse
import base64
import gzip
import hashlib
import io
import json
import logging
import re
import secrets
import shutil
import subprocess
import tarfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAPSHOTS = {
    "3db9a2687d57def612a64e6582269f6c2f86dd258dfd98f9525ab69db721e531": "2026-12-15_04_52_45",
    "f3ca701a8795e2eca469ec3657b93da9e3f4f71b3a0b908af2e8c778a43e422c": "2026-12-20_15_29_26",
}
IMAGE = "ghcr.io/remnashop/remnashop:v1.2.1"
LOG = logging.getLogger("rehearsal")
REPLAY_FLAG = b"SET LOCAL rehearsal.replay = 'off';"


@contextmanager
def timed(stage: str) -> Iterator[None]:
    started = time.perf_counter()
    yield
    LOG.info("%s: %.2f s", stage, time.perf_counter() - started)


def shop_section(archive: Path) -> bytes:
    # Validate the same open file we consume. Never extract the directory, roles or other DBs.
    with archive.open("rb") as stream:
        stamp = SNAPSHOTS.get(hashlib.file_digest(stream, "sha256").hexdigest())
        if not stamp:
            raise ValueError("Unexpected archive. Review a new snapshot before trusting its SQL.")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as backup:
            member = backup.getmember(f"bot_dump_{stamp}.sql.gz")
            if not member.isfile() or not (compressed := backup.extractfile(member)):
                raise ValueError("Shop dump missing")
            data = gzip.decompress(compressed.read())
    marker = b"\\connect remnashop\n"
    if data.count(marker) != 1:
        raise ValueError("Expected exactly one shop database")
    body, end, _ = data.split(marker)[1].partition(b"-- PostgreSQL database dump complete")
    if not end or not body.startswith(b"\\restrict "):
        raise ValueError("Unexpected database section")
    if any(line.startswith(b"\\") and line != b"\\." for line in body.splitlines()[1:]):
        raise ValueError("Unexpected psql command in shop section")
    return body


def docker(*args: str, data: bytes = b"", timeout: int = 150) -> bytes:
    # SQL and COPY data travel only through stdin. Errors can include entire customer records.
    result = subprocess.run(
        ["docker", *args], input=data, capture_output=True, timeout=timeout, check=False
    )
    if result.returncode:
        # Only expose stable diagnostics, never the unsolicited detail/context of a query.
        hints = [
            line[:120]
            for line in result.stderr.decode(errors="replace").splitlines()
            if line.startswith("ERROR:  rehearsal:")
        ]
        # Line numbers pinpoint failed offline assertions without showing private data.
        for match in re.finditer(rb'File "<stdin>", line ([0-9]+)', result.stderr):
            hints.append("stdin:" + match[1].decode("ascii"))
        for match in re.finditer(
            rb'File "[^"]*/pilot_tobevpn/([a-z_]+.py)", line ([0-9]+)', result.stderr
        ):
            hints.append(match[1].decode("ascii") + ":" + match[2].decode("ascii"))
        raise RuntimeError(f"Docker {args[0]} failed ({result.returncode}) " + " ".join(hints))
    return result.stdout


def sql(container: str, body: bytes, role: str = "remnashop") -> bytes:
    return docker(
        "exec",
        "-i",
        container,
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        role,
        "-d",
        role,
        data=body,
    )


@contextmanager
def database(label: str) -> Iterator[str]:
    # The migration container can share the target's loopback. Neither DB has an external NIC.
    name = f"rs-rehearsal-{label}-{secrets.token_hex(5)}"
    container = (
        docker(
            "run",
            "--rm",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--log-driver",
            "none",
            "--tmpfs",
            "/var/lib/postgresql/data:rw,nosuid,noexec,size=512m",
            "--memory=768m",
            "--pids-limit=128",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "postgres:17",
            "postgres",
            "-c",
            "listen_addresses=127.0.0.1" if label == "target" else "listen_addresses=",
            "-c",
            "log_min_error_statement=panic",
        )
        .decode()
        .strip()
    )
    try:
        # Sample cluster files, WAL and temporary space together. Never mount a host path.
        docker(
            "exec",
            "-d",
            container,
            "sh",
            "-ec",
            'while :; do df -kP "$PGDATA" | tail -1 >> /tmp/space; sleep 0.25; done',
        )
        # Wait until initdb's temporary server has exited.
        docker(
            "exec",
            container,
            "sh",
            "-ec",
            'until [ "$(cat /proc/1/comm)" = postgres ] && pg_isready -U postgres; '
            "do sleep 1; done",
            timeout=60,
        )
        sql(
            container,
            b"CREATE ROLE remnashop LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;"
            b"CREATE DATABASE remnashop OWNER remnashop;",
            "postgres",
        )
        yield container
    finally:
        docker("stop", "-t", "2", container)


def test_environment() -> list[str]:
    # Importing upstream DTOs also initializes AppConfig. Never load the shop's .env.
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    env = [
        "DATABASE_HOST=127.0.0.1",
        "DATABASE_NAME=remnashop",
        "DATABASE_USER=remnashop",
        "DATABASE_PASSWORD=unused",
        "APP_DOMAIN=rehearsal.invalid",
        f"APP_CRYPT_KEY={key}",
        "APP_JWT_SECRET=" + secrets.token_hex(32),
        "REDIS_HOST=127.0.0.1",
        "REDIS_PASSWORD=unused",
        "REMNAWAVE_HOST=http://127.0.0.1:3000",
        "REMNAWAVE_TOKEN=unused",
        "REMNAWAVE_WEBHOOK_SECRET=" + secrets.token_hex(32),
    ]
    return [arg for item in env for arg in ("-e", item)]


def migrate(target: str) -> None:
    # Alembic only. No API, queue, panel, Telegram, worker or scheduler in this namespace.
    docker(
        "run",
        "--rm",
        "--network",
        f"container:{target}",
        "--entrypoint",
        "alembic",
        *test_environment(),
        IMAGE,
        "-c",
        "alembic.ini",
        "upgrade",
        "head",
    )


def require_schema(container: str, revision: str, count: int) -> None:
    result = sql(
        container,
        b"SELECT version_num FROM alembic_version;"
        b"SELECT count(*) FROM pg_tables WHERE schemaname='public';",
    )
    if result.splitlines() != [revision.encode(), str(count).encode()]:
        raise ValueError(f"Expected schema {revision} with {count} tables")


def prepare_pair(source: str, target: str, body: bytes) -> None:
    with timed("Restore source 0075"):
        sql(source, body)
        sql(source, b"ALTER DATABASE remnashop SET default_transaction_read_only = on;", "postgres")
        require_schema(source, "0075", 37)
    with timed("Create empty 1069 via upstream Alembic"):
        migrate(target)
        require_schema(target, "1069", 72)


def sql_file(name: str) -> bytes:
    return (HERE / name).read_bytes().replace(b"\r\n", b"\n")


def import_sql(name: str, rows: bytes) -> bytes:
    # Keep COPY's backslash escaping intact, including embedded newlines in descriptions.
    template = sql_file(name).replace(b"-- import helpers\n", sql_file("import-helpers.sql"))
    if not rows.endswith(b"\n") or b"\n\\.\n" in b"\n" + rows:
        raise ValueError("Invalid COPY stream")
    return template.replace(b"-- copy stream\n", rows)


def catalog_sql(rows: bytes, *, replay: bool = False) -> bytes:
    script = import_sql("import-catalog.sql", rows)
    if replay:
        script = script.replace(REPLAY_FLAG, b"SET LOCAL rehearsal.replay = 'on';", 1)
    return script


def media_rows(archive: Path) -> bytes:
    # Read only the four files audited in 4.2.1, without extracting anything to disk.
    with archive.open("rb") as stream:
        stamp = SNAPSHOTS.get(hashlib.file_digest(stream, "sha256").hexdigest())
        if not stamp:
            raise ValueError("Archive changed during rehearsal")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as backup:
            nested = backup.extractfile(f"bot_dir_{stamp}.tar.gz")
            if not nested:
                raise ValueError("Assets archive missing")
            directory = io.BytesIO(nested.read())
    return asset_rows(directory)


def asset_rows(directory: io.BytesIO) -> bytes:
    selected = {
        "banners/default.jpg": 102840,
        "banners/ru/earning.png": 386498,
        "translations/ru/custom.ftl": 1486,
        "translations/en/custom.ftl": 1176,
    }
    rows = bytearray()
    with tarfile.open(fileobj=directory, mode="r|gz") as files:
        for member in files:
            path = member.name.removeprefix("remnashop/assets/")
            if path not in selected or not member.name.startswith("remnashop/assets/"):
                continue
            if not member.isfile() or member.size != selected.pop(path):
                raise ValueError("Unexpected media entry")
            handle = files.extractfile(member)
            if not handle:
                raise ValueError("Media missing")
            content = handle.read()
            payload = {"bytes": content.hex(), "sha256": hashlib.sha256(content).hexdigest()}
            rows.extend(f"assets\t{path}\t{json.dumps(payload)}\n".encode("ascii"))
    if selected:
        raise ValueError("Incomplete media set")
    return bytes(rows)


def check_catalog(target: str) -> bytes:
    report = sql(target, (HERE / "check-catalog.sql").read_bytes())
    if len(report.splitlines()) != 18:
        raise RuntimeError("Missing catalog fingerprints")
    return report


def expect_rejection(target: str, rows: bytes, reason: str) -> None:
    try:
        sql(target, catalog_sql(rows))
    except RuntimeError as error:
        if reason in str(error):
            return
        raise
    raise RuntimeError(f"Import should have failed: {reason}")


def check_failures(target: str, rows: bytes) -> None:
    # Missing prices must abort before writing. A late conflict must undo preceding inserts.
    lines = rows.splitlines(keepends=True)
    lines.remove(next(line for line in lines if line.startswith(b"prices\t")))
    expect_rejection(target, b"".join(lines), "incomplete or invalid prices")
    sql(target, b"INSERT INTO pricing_settings(id, anchor_currency) VALUES (1, 'USD');")
    expect_rejection(target, rows, "row mismatch in pricing_settings")
    result = sql(
        target,
        b"SELECT anchor_currency FROM pricing_settings;"
        b"SELECT count(*) FROM plans; SELECT count(*) FROM payment_gateways;"
        b"SELECT count(*) FROM pg_namespace WHERE nspname='fork_import';",
    )
    if result.splitlines() != [b"USD", b"0", b"0", b"0"]:
        raise RuntimeError("Rollback failed")
    sql(target, b"DELETE FROM pricing_settings WHERE id=1 AND anchor_currency='USD';")
    LOG.info("Incomplete price set rejected, conflicting settings rolled back")


def import_catalog(source: str, target: str, test_failures: bool) -> None:
    export = (HERE / "export-catalog.sql").read_bytes()
    rows = sql(source, export)
    if test_failures:
        check_failures(target, rows)
    sql(target, catalog_sql(rows))
    first = check_catalog(target)
    repeated = sql(source, export)
    if repeated != rows:
        raise RuntimeError("Source changed during rehearsal")
    sql(target, catalog_sql(repeated))
    if check_catalog(target) != first:
        raise RuntimeError("Second pass changed the catalog")
    for row in first.splitlines():
        entity, count, _ = row.decode("ascii").split("|")
        LOG.info("%-16s %s", entity, count)
    LOG.info("Both passes verified. Catalog, mapping and review rows unchanged.")


def data_sql(rows: bytes) -> bytes:
    return import_sql("import-data.sql", rows).replace(
        b"-- data checks\n", sql_file("check-data.sql")
    )


def check_pending_orders(target: str, rows: bytes) -> None:
    script = import_sql("import-data.sql", rows)
    seed = sql_file("check-pending.sql")
    insertion, marker, checks = seed.partition(b"-- After import\n")
    guard = b"DO $$\nBEGIN\n    PERFORM pg_temp.require"
    commit = b"-- data checks\nCOMMIT;"
    if not marker or guard not in script or script.count(commit) != 1:
        raise RuntimeError("Pending rehearsal no longer matches the import")
    script = script.replace(guard, insertion + guard, 1)
    for rejected in (
        b"UPDATE incoming SET data = data || '{\"issued_by\":1}'::jsonb",
        b'UPDATE incoming SET data = data || \'{"gateway_type":"CRYPTOBOT"}\'::jsonb',
        b'UPDATE incoming SET data = data || \'{"payment_method":"6"}\'::jsonb',
        b"UPDATE incoming SET data = jsonb_set(data,'{pricing,discount_source}','\"purchase\"')",
    ):
        statement = rejected + b" WHERE kind='transactions' AND key='2147483000';\n"
        try:
            sql(target, script.replace(guard, statement + guard, 1))
        except RuntimeError as error:
            if "pending order requires review" not in str(error):
                raise
        else:
            raise RuntimeError("Import accepted an ambiguous pending order")
    sql(target, script.replace(commit, checks + b"\nROLLBACK;"))
    LOG.info("Pending Platega and Valutix orders projected; ambiguous orders rejected")


def check_data_rollback(target: str, rows: bytes) -> None:
    # Omit the four assets. This fails the last check, after all business inserts.
    try:
        sql(target, data_sql(rows))
    except RuntimeError as error:
        if "delivery, media or queue mismatch" not in str(error):
            raise
    else:
        raise RuntimeError("Import accepted an incomplete media set")
    state = sql(
        target,
        b"SELECT count(*) FROM users; SELECT count(*) FROM transactions;"
        b"SELECT count(*) FROM fork_import.id_map;"
        b"SELECT to_regclass('fork_import.source_rows') IS NULL;",
    )
    if state.splitlines() != [b"0", b"0", b"128", b"t"]:
        raise RuntimeError("Data rollback failed")
    LOG.info("Missing assets rejected. Business rows rolled back, catalog retained.")


def check_upstream_models(target: str) -> None:
    # Parse the JSON with the release's own readers in another disconnected process.
    records = sql(
        target,
        b"SELECT jsonb_build_array('plan', plan_snapshot) FROM subscriptions UNION ALL "
        b"SELECT jsonb_build_array('plan', plan_snapshot) FROM transactions UNION ALL "
        b"SELECT jsonb_build_array('broadcast', audience, contents, buttons) FROM broadcasts;",
    )
    count = len(records.splitlines())
    if count not in (4751, 4951):
        raise ValueError("Unexpected plan and broadcast count")
    reader = """
import sys,json
from app.modules.subscriptions.dto import PlanSnapshot
from app.core.enums import Locale
from app.modules.broadcasts.dto import BroadcastAudienceDto, BroadcastButtonDto, BroadcastContentDto
count=0
for line in sys.stdin:
    kind, *data=json.loads(line)
    if kind=='plan':
        PlanSnapshot.from_json(data[0])
    else:
        # The pilot validates its additional AVAILABLE_TASKS filter separately.
        data[0].pop('available_tasks', None)
        BroadcastAudienceDto.model_validate(data[0])
        for locale, content in data[1].items():
            Locale(locale)
            BroadcastContentDto.model_validate(content)
        for button in data[2]:
            BroadcastButtonDto.model_validate(button)
    count+=1
if count!=int(sys.argv[1]):
    sys.exit(1)
"""
    docker(
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--log-driver",
        "none",
        "--entrypoint",
        "python",
        *test_environment(),
        IMAGE,
        "-c",
        reader,
        str(count),
        data=records,
    )
    LOG.info("1.2.1 readers accepted %d plan and broadcast records", count)


def import_data(source: str, target: str, archive: Path, test_failures: bool) -> bytes:
    rows = sql(source, sql_file("export-data.sql"))
    assets = media_rows(archive)
    if test_failures:
        check_data_rollback(target, rows)
        check_pending_orders(target, rows + assets)
    report = sql(target, data_sql(rows + assets))
    for row in report.splitlines():
        entity, count = row.decode("ascii").split("|")
        LOG.info("%-20s %s", entity, count)
    return hashlib.sha256(rows).digest()


def space(container: str, label: str) -> None:
    size = int(sql(container, b"SELECT pg_database_size(current_database());"))
    samples = docker("exec", container, "cat", "/tmp/space").splitlines()
    peak = max(int(line.split()[2]) for line in samples)
    capacity = int(samples[-1].split()[1])
    LOG.info(
        "%s: database %d bytes, tmpfs peak %d KiB, min free %d KiB",
        label,
        size,
        peak,
        capacity - peak,
    )


def fingerprint(container: str) -> dict[str, bytes]:
    result = {}
    for row in sql(container, sql_file("fingerprint.sql")).splitlines():
        kind, name, metrics = row.split(b"|", 2)
        result[f"{kind.decode()} {name.decode()}"] = metrics
    tables = sum(key.startswith("table ") for key in result)
    if tables != 79 or len(result) == tables:
        raise RuntimeError("Incomplete table or sequence fingerprints")
    LOG.info("Fingerprinted %s tables and %s sequences", tables, len(result) - tables)
    return result


def compare(container: str, baseline: dict[str, bytes]) -> None:
    current = fingerprint(container)
    changed = [
        key for key in baseline.keys() | current.keys() if baseline.get(key) != current.get(key)
    ]
    if changed:
        raise RuntimeError(f"Data or sequence mismatch: {sorted(changed)}")


def reconcile(source: str, target: str, digest: bytes) -> None:
    script = sql_file("reconcile.sql")
    expected = sql(source, b"\\set source on\n" + script)
    actual = sql(target, b"\\set source off\n" + script)
    if not expected or actual != expected:
        raise RuntimeError("Source/target totals mismatch")
    archived = sql(
        target,
        b"COPY (SELECT kind,key,data FROM fork_import.source_rows ORDER BY kind,key) TO STDOUT;",
    )
    if hashlib.sha256(archived).digest() != digest:
        raise RuntimeError("Source archive differs from the exported snapshot")
    LOG.info("Matched %d control groups and the complete archive", len(actual.splitlines()))


def replay(source: str, target: str, archive: Path, expected_digest: bytes) -> None:
    # Explicit replay is private to the same ephemeral pair after a verified first pass.
    rows = sql(source, sql_file("export-data.sql"))
    if hashlib.sha256(rows).digest() != expected_digest:
        raise RuntimeError("Source changed before replay")
    catalog = sql(source, sql_file("export-catalog.sql"))
    sql(target, catalog_sql(catalog, replay=True))
    sql(target, data_sql(rows + media_rows(archive)))


def recovery(source: str, target: str, baseline: dict[str, bytes], digest: bytes) -> None:
    # The unredacted custom-format dump only lives in memory.
    with timed("pg_dump 1069"):
        dump = docker("exec", target, "pg_dump", "-Fc", "-U", "remnashop", "remnashop")
    LOG.info("Recovery dump: %d bytes", len(dump))
    with database("recovery") as restored:
        with timed("pg_restore 1069"):
            docker(
                "exec",
                "-i",
                restored,
                "pg_restore",
                "--single-transaction",
                "--exit-on-error",
                "-U",
                "remnashop",
                "-d",
                "remnashop",
                data=dump,
            )
        require_schema(restored, "1069", 72)
        with timed("Verify recovery"):
            compare(restored, baseline)
            reconcile(source, restored, digest)
            check_upstream_models(restored)
        space(restored, "Recovery")


def run_full(source: str, target: str, archive: Path, test_failures: bool) -> None:
    with timed("First business import"):
        digest = import_data(source, target, archive, test_failures)
    with timed("Verify first import"):
        check_upstream_models(target)
        reconcile(source, target, digest)
        baseline = fingerprint(target)
    space(target, "Target after first import")
    with timed("Replay catalog and business data in populated target"):
        replay(source, target, archive, digest)
    with timed("Verify replay"):
        compare(target, baseline)
        reconcile(source, target, digest)
    space(target, "Target after replay")
    with timed("Recovery including new cluster and checks"):
        recovery(source, target, baseline, digest)
    space(source, "Source")
    space(target, "Target")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Audited bot archive from December 15 or 20")
    parser.add_argument("--test-failures", action="store_true", help="Also test rollback")
    parser.add_argument("--catalog-only", action="store_true", help="Stop after step 4.2.2")
    args = parser.parse_args()
    LOG.info(
        "Archive filesystem free: %d MiB", shutil.disk_usage(args.archive.parent).free // 2**20
    )
    with timed("End-to-end rehearsal"):
        with timed("Validate archive and read shop dump"):
            body = shop_section(args.archive)
        with database("source") as source, database("target") as target:
            prepare_pair(source, target, body)
            with timed("Catalog including its duplicate check"):
                import_catalog(source, target, args.test_failures)
            if not args.catalog_only:
                run_full(source, target, args.archive, args.test_failures)
    LOG.info("Temporary databases removed.")


if __name__ == "__main__":
    main()

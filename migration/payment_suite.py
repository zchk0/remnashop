"""Run 1.2.1 tests against disposable PostgreSQL and Valkey, never the pilot DB."""

import argparse
import io
import tarfile
import logging
import shutil
import subprocess
import sysconfig
import tempfile
from pathlib import Path

import rehearse as lab

from pilot import build_devices

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"


def suite(paths: list[str]) -> None:
    build_devices()
    with tempfile.TemporaryDirectory() as tmp, lab.database("target") as target:
        # Legacy migration 0023 writes pg_database. Only synthetic tests use this
        # disposable cluster, which has no external network or persistent volume.
        lab.sql(target, b"ALTER ROLE remnashop SUPERUSER;", "postgres")
        deps = Path(tmp)
        # Only pure Python modules. Never mount the host venv, project .env or docker socket.
        for module in (
            "pytest",
            "_pytest",
            "pytest_asyncio",
            "xdist",
            "execnet",
            "pluggy",
            "iniconfig",
            "pygments",
            "packaging",
        ):
            shutil.copytree(
                Path(sysconfig.get_path("purelib")) / module,
                deps / module,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for name in ("pytest_asyncio", "pytest", "pluggy", "pytest_xdist", "execnet"):
            for meta in (Path(sysconfig.get_path("purelib"))).glob(name + "-*.dist-info"):
                shutil.copytree(meta, deps / meta.name)
        shutil.copy2(Path(sysconfig.get_path("purelib")) / "py.py", deps)
        shutil.copytree(
            BACKEND / "tests", deps / "tests", ignore=shutil.ignore_patterns("__pycache__")
        )
        # Avoid thousands of small file reads over Docker Desktop bind mounts.
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w") as archive:
            for path in deps.iterdir():
                dest = "opt/remnashop/tests" if path.name == "tests" else "tmp/deps/" + path.name
                archive.add(path, arcname=dest)
            archive.add(BACKEND.parent / "docker-entrypoint.sh", arcname="opt/docker-entrypoint.sh")
            archive.add(BACKEND / "pyproject.toml", arcname="opt/remnashop/pyproject.toml")
            for relative in (
                "features/gateway-settings/logos",
                "shared/api/openapi.json",
                "shared/i18n/locales",
                "pages/broadcasts/details/RecipientsTable.tsx",
            ):
                archive.add(
                    BACKEND.parent / "frontend/src" / relative,
                    arcname="opt/frontend/src/" + relative,
                )
            for sql in (HERE / "tobevpn").glob("*.sql"):
                archive.add(sql, arcname="opt/migration/tobevpn/" + sql.name)
        network = ["--network", f"container:{target}"]
        cache = (
            lab.docker(
                "run",
                "--rm",
                "-d",
                *network,
                "valkey/valkey:9-alpine",
                "valkey-server",
                "--bind",
                "127.0.0.1",
                "--requirepass",
                "unused",
            )
            .decode()
            .strip()
        )
        try:
            result = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    *network,
                    *lab.test_environment(),
                    "-e",
                    "PYTHONPATH=/tmp/deps",
                    "--tmpfs",
                    "/opt/remnashop/frontend",
                    "-e",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "-i",
                    "--entrypoint",
                    "python",
                    "remnashop-migration-telegram:1.2.1",
                    "-c",
                    "import sys,tarfile,os; "
                    "tarfile.open(fileobj=sys.stdin.buffer,mode='r|').extractall('/',filter='data'); "
                    # Worker discovery resolves ../backend relative to the repository entrypoint.
                    "os.symlink('/opt/remnashop', '/opt/backend'); "
                    "os.execv(sys.executable,[sys.executable,'-m','pytest',*sys.argv[1:]])",
                    "-p",
                    "no:cacheprovider",
                    "--tb=short",
                    "--disable-warnings",
                    "-q",
                    "-n",
                    "2",
                    "--maxfail=30",
                    *paths,
                ],
                input=payload.getvalue(),
                check=False,
                timeout=3600,
            )
            if result.returncode:
                raise SystemExit(result.returncode)
        finally:
            lab.docker("stop", "-t", "2", cache)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        default=[
            "tests/modules/gateways",
            "tests/modules/transactions",
            "tests/modules/recurring_payments",
            "tests/pilot_payments",
        ],
    )
    suite(parser.parse_args().paths)

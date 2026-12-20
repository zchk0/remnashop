"""Run 1.2.1 tests against disposable PostgreSQL and Valkey, never the pilot DB."""

import argparse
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
        logos = deps / "logos"
        shutil.copytree(BACKEND.parent / "frontend/src/features/gateway-settings/logos", logos)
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
                    "-v",
                    f"{deps.as_posix()}:/tmp/deps:ro",
                    "-v",
                    f"{deps.as_posix()}/tests:/opt/remnashop/tests:ro",
                    "-v",
                    f"{BACKEND.as_posix()}/pyproject.toml:/opt/remnashop/pyproject.toml:ro",
                    "-v",
                    f"{logos.as_posix()}:/opt/frontend/src/features/gateway-settings/logos:ro",
                    "-v",
                    f"{BACKEND.parent.as_posix()}/frontend/src/shared/api/openapi.json:/opt/frontend/src/shared/api/openapi.json:ro",
                    "-v",
                    f"{HERE.as_posix()}/tobevpn:/opt/migration/tobevpn:ro",
                    "--entrypoint",
                    "python",
                    "remnashop-migration-telegram:1.2.1",
                    "-m",
                    "pytest",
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

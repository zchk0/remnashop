"""Run device API contract tests in the isolated 4.2 rehearsal network."""

import argparse
import logging
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import rehearse as lab



def verify_telegram(network: list[str], options: list[str]) -> None:
    service_options = options.copy()
    service_options[service_options.index("--log-driver") + 1] = "local"
    service = (
        lab.docker(
            "run",
            "--rm",
            "-d",
            *service_options,
            "remnashop-migration-fork:0075",
            "uvicorn",
            "pilot_tobevpn.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            "8010",
            "--no-access-log",
        )
        .decode()
        .strip()
    )
    try:
        # A separate, real 1.2.1 dispatcher shares only the isolated network namespace.
        wait = """import time,urllib.request
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for _ in range(90):
    try:
        with http.open("http://127.0.0.1:8010/health",timeout=1) as response:
            if response.status==200:
                break
    except OSError:
        pass
    time.sleep(1)
else:
    raise RuntimeError("Device UI did not start")
"""
        try:
            lab.docker("exec", service, "python", "-c", wait)
        except RuntimeError as error:
            log = subprocess.run(
                ["docker", "logs", "--tail", "60", service],
                capture_output=True,
                check=False,
                timeout=15,
            )
            raw = log.stdout + log.stderr
            exceptions = re.findall(rb"^([a-zA-Z0-9._]+(?:Error|Exception)):", raw, re.MULTILINE)
            summary = ", ".join(sorted({name.decode("ascii") for name in exceptions}))
            phase = "started" if b"Application startup complete" in raw else "startup incomplete"
            raise RuntimeError(f"Device UI not ready ({phase}) {summary}") from error
        output = lab.docker(
            "run",
            "--rm",
            "-i",
            *network,
            *lab.test_environment(),
            "-e",
            "PILOT_DEVICE_KEY=offline-only",
            "--entrypoint",
            "python",
            "remnashop-migration-telegram:1.2.1",
            "-",
            data=(Path(__file__).parent / "telegram/check.py").read_bytes(),
        )
        if not output.endswith(b"OK\n"):
            raise RuntimeError("Telegram checks incomplete")
        logging.info("Telegram UI checks passed")
    finally:
        lab.docker("stop", "-t", "2", service)


@contextmanager
def isolated_services(target: str) -> Iterator[tuple[list[str], list[str]]]:
    network = ["--network", "container:" + target, "--log-driver", "none"]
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
            "--save",
            "",
        )
        .decode()
        .strip()
    )
    try:
        extra = [
            "PILOT_DEVICE_KEY=offline-only",
            "BOT_TOKEN=1234:offline-placeholder",
            "BOT_OWNER_ID=1",
            "BOT_SECRET_TOKEN=offline",
            "BOT_SUPPORT_USERNAME=pilot_support",
            "REMNAWAVE_API_VERSION=3",
            "REDIS_NAME=9",
            "TOBEVPN_ENABLED=true",
        ]
        options = [
            *network,
            *lab.test_environment(),
            *(arg for item in extra for arg in ("-e", item)),
            "-v",
            f"{Path(__file__).parent.resolve().as_posix()}/tobevpn:/opt/remnashop/pilot_tobevpn:ro",
        ]
        yield network, options
    finally:
        lab.docker("stop", "-t", "2", cache)


def verify(target: str, *, telegram_only: bool = False) -> None:
    with isolated_services(target) as (network, options):
        if telegram_only:
            verify_telegram(network, options)
            return
        output = lab.docker(
            "run",
            "--rm",
            *options,
            "remnashop-migration-fork:0075",
            "python",
            "-m",
            "pilot_tobevpn.smoke",
        )
        if not output.endswith(b"OK\n"):
            raise RuntimeError("Device checks incomplete")
        logging.info("ToBeVPN checks passed")
        verify_telegram(network, options)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--telegram-only", action="store_true", help="Skip device API checks")
    args = parser.parse_args()
    archive = args.archive
    body = lab.shop_section(archive)
    from pilot import build_devices

    build_devices()
    with lab.database("source") as source, lab.database("target") as target:
        lab.prepare_pair(source, target, body)
        lab.import_catalog(source, target, False)
        lab.import_data(source, target, archive, False)
        verify(target, telegram_only=args.telegram_only)


if __name__ == "__main__":
    main()

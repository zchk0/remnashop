"""Race Telegram 1.2.1 and ToBeVPN against a private, disposable 1069 database."""

import argparse
import logging
from pathlib import Path

import rehearse as lab
from check_tobevpn import isolated_services

from pilot import build_devices

HERE = Path(__file__).parent.resolve() / "promos"


def verify_promos(target: str) -> None:
    with isolated_services(target) as (network, options):
        service = (
            lab.docker(
                "run",
                "--rm",
                "-d",
                *options,
                "-v",
                f"{HERE.as_posix()}:/opt/remnashop/test_promos:ro",
                "remnashop-migration-fork:0075",
                "python",
                "-m",
                "test_promos.server",
            )
            .decode()
            .strip()
        )
        try:
            output = lab.docker(
                "run",
                "--rm",
                "-i",
                *network,
                *lab.test_environment(),
                "--entrypoint",
                "python",
                "remnashop-migration-telegram:1.2.1",
                "-",
                data=(HERE / "race.py").read_bytes(),
                timeout=210,
            )
            if not output.endswith(b"OK\n"):
                raise RuntimeError("Promocode checks incomplete")
            logging.info("Telegram and ToBeVPN concurrent activation checks passed")
        finally:
            lab.docker("stop", "-t", "2", service)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    archive = parser.parse_args().archive
    body = lab.shop_section(archive)
    build_devices()
    with lab.database("target") as target:
        with lab.database("source") as source:
            lab.prepare_pair(source, target, body)
            lab.import_catalog(source, target, False)
            lab.import_data(source, target, archive, False)
        verify_promos(target)


if __name__ == "__main__":
    main()

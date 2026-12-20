"""Rehearse 4.3.2 only on a frozen snapshot and temporary offline databases."""

import argparse
import logging
from pathlib import Path

import rehearse as lab
from check_tobevpn import isolated_services

from pilot import build_devices

HERE = Path(__file__).parent.resolve() / "sessions"


def verify_sessions(source: str, target: str) -> None:
    with isolated_services(target) as (_, options):
        args = [
            "run",
            "--rm",
            "-i",
            *options,
            "-v",
            f"{HERE.as_posix()}:/opt/remnashop/session_checks:ro",
            "remnashop-migration-fork:0075",
            "python",
            "-m",
        ]
        # Only send to the disposable container via stdin. Never write the stream to disk.
        result = lab.docker(
            *args,
            "session_checks.transfer",
            data=lab.sql(source, (HERE / "export.sql").read_bytes()),
        )
        counts = result.splitlines()[-1].split()
        if len(counts) != 8 or counts[0] != b"ROLLBACK" or not all(v.isdigit() for v in counts[1:]):
            raise RuntimeError("Missing rollback confirmation")
        logging.info(
            "Rolled back. Total %d, renewable %d, access valid %d, revoked %d, expired %d, "
            "verified %d, push %d",
            *map(int, counts[1:]),
        )
        if not lab.docker(*args, "session_checks.probe").endswith(b"OK\n"):
            raise RuntimeError("Synthetic session tests failed")
        logging.info("Synthetic handover, rotation, logout and replay checks passed")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    archive = parser.parse_args().archive
    body = lab.shop_section(archive)
    build_devices()
    with lab.database("source") as source, lab.database("target") as target:
        lab.prepare_pair(source, target, body)
        lab.import_catalog(source, target, False)
        lab.import_data(source, target, archive, False)
        verify_sessions(source, target)


if __name__ == "__main__":
    main()

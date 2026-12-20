"""Verify the imported dashboard access on the frozen snapshot in an offline lab."""

import argparse
import logging
import secrets
from pathlib import Path

import rehearse as lab
from check_tobevpn import isolated_services

from pilot import build_devices

HERE = Path(__file__).resolve().parent


def verify_access(source: str, target: str, archive: Path) -> None:
    with isolated_services(target) as (network, options):
        result = lab.docker(
            "run",
            "--rm",
            "-i",
            *options,
            "-e",
            "CABINET_PROXY_SECRET=" + secrets.token_hex(32),
            "-e",
            "APP_SECURE_COOKIES=true",
            "--entrypoint",
            "python",
            "remnashop-migration-api:1.2.1",
            "-",
            data=(HERE / "access" / "probe.py").read_bytes(),
        )
        telegram = lab.docker(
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
            data=(HERE / "access" / "telegram.py").read_bytes(),
        )
    if not result.endswith(b"OK\n"):
        raise RuntimeError("Dashboard access probe did not finish")
    if not telegram.endswith(b"OK\n"):
        raise RuntimeError("Telegram start routing probe did not finish")
    logging.info(
        "Imported owner, staff, dashboard/cabinet sessions, API scope and IP checks passed"
    )
    logging.info("Telegram cabinet login, ads, referrals and ToBeVPN start routes are distinct")
    rows = lab.sql(source, lab.sql_file("export-data.sql"))
    try:
        lab.sql(target, lab.data_sql(rows + lab.media_rows(archive)))
    except RuntimeError as error:
        if "target access already configured" not in str(error):
            raise
    else:
        raise RuntimeError("Import accepted an already configured dashboard")
    logging.info("Import blocked after dashboard setup")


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
        verify_access(source, target, archive)


if __name__ == "__main__":
    main()

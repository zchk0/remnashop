"""Rehearse broadcast and consent import without connecting any delivery provider."""

import argparse
import logging
from pathlib import Path

import rehearse as lab
from check_tobevpn import isolated_services

from pilot import build_devices

HERE = Path(__file__).parent / "delivery"

COMPILE_SOURCE_AUDIENCE = b"""
import json, sys
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect
from src.application.dto.earning import EarningSettingsDto
from src.infrastructure.database.dao.user import UserDaoImpl
from src.infrastructure.database.models.user import User

settings = json.load(sys.stdin)
dao = object.__new__(UserDaoImpl)  # Only the query builder, no connections needed.
fields = ('enabled', 'audience', 'allowed_telegram_ids')
policy = EarningSettingsDto(**{key: settings[key] for key in fields})
stmt = dao._filter_available_task_recipients(select(User.id), policy, [], None)
print(stmt.order_by(User.id).compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
"""

ARCHIVE_DUE_NOTIFICATION = b"""
WITH marker AS (SELECT gen_random_uuid() AS id)
INSERT INTO fork_import.source_rows(kind,key,data)
SELECT kind, marker.id::text, data || jsonb_build_object('id',marker.id,'published_at',now(),
   'expires_at',now()+interval '1 day','scheduled_delivery',jsonb_build_object('push',true))
FROM marker CROSS JOIN fork_import.source_rows
WHERE kind='tobevpn_notifications';
"""

SCHEDULED_CAMPAIGN = b"""
BEGIN;
CREATE TEMP TABLE incoming(kind text, key text, data jsonb);
INSERT INTO incoming VALUES
    ('broadcasts','1','{"status":"SCHEDULED","audience":"ALL","channel":"EMAIL",
       "scheduled_at":"2026-12-15T00:00:00Z","email_subject":"Rehearsal subject",
       "payload":{"i18n_kwargs":{"content":"<b>Rehearsal body</b>"}}}'),
    ('broadcasts','2','{"status":"COMPLETED","audience":"ALL","channel":"TELEGRAM",
       "channel_id":-10001,"channel_message_id":42}'),
    ('broadcast_messages','11','{"broadcast_id":1,"user_id":7,"status":"PENDING"}'),
    ('broadcast_messages','12','{"broadcast_id":2,"user_id":7,"status":"SENT","message_id":6}');
"""

CHECK_SCHEDULE = b"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM new_broadcasts WHERE id=1 AND status='DRAFT'
        AND delivery='EMAIL' AND email_contents#>>'{ru,subject}'='Rehearsal subject'
        AND audience='{"has_telegram":false,"has_email":false}'::jsonb AND total_count=0
        AND NOT post_to_channel AND channel_message_id IS NULL)
        OR NOT EXISTS (SELECT FROM new_broadcasts WHERE id=2 AND status='COMPLETED'
            AND post_to_channel AND channel_chat_id=-10001 AND channel_message_id=42)
        OR EXISTS (SELECT FROM new_recipients WHERE broadcast_id=1)
        OR NOT EXISTS (SELECT FROM new_recipients WHERE broadcast_id=2
            AND channel='TELEGRAM' AND status='SENT' AND telegram_message_id=6)
    THEN RAISE EXCEPTION 'rehearsal: schedule or channel post projection mismatch'; END IF;
END $$;
ROLLBACK;
"""


def source_audience(source: str) -> set[int]:
    settings = lab.sql(source, b"SELECT earning FROM settings;")
    compiled = lab.docker(
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--log-driver",
        "none",
        *lab.test_environment(),
        "-e",
        "BOT_TOKEN=1234:offline-placeholder",
        "-e",
        "BOT_SECRET_TOKEN=offline",
        "-e",
        "BOT_OWNER_ID=1",
        "-e",
        "BOT_SUPPORT_USERNAME=pilot_support",
        "--entrypoint",
        "python",
        "remnashop-migration-fork:0075",
        "-c",
        COMPILE_SOURCE_AUDIENCE.decode("ascii"),
        data=settings,
    )
    return {int(row) for row in lab.sql(source, compiled + b";").splitlines()}


def verify(target: str, expected: set[int]) -> None:
    _, marker, projection = lab.sql_file("import-data.sql").partition(b"-- Receipt rows")
    sql, end, _ = projection.partition(b"-- Queryable fork data")
    if not (marker and end):
        raise RuntimeError("Cannot find the broadcast import projection")
    lab.sql(target, SCHEDULED_CAMPAIGN + marker + sql + CHECK_SCHEDULE)
    logging.info("A scheduled email was kept as a draft and a channel post ID was retained")
    lab.sql(target, ARCHIVE_DUE_NOTIFICATION)
    with isolated_services(target) as (_, options):
        lab.docker(
            "run",
            "--rm",
            *options,
            "--entrypoint",
            "python",
            "remnashop-migration-fork:0075",
            "-c",
            "import asyncio; from pilot_tobevpn.app import AppConfig, install; "
            "asyncio.run(install(AppConfig.get()))",
        )
        audience = {
            int(row)
            for row in lab.sql(
                target, b"SELECT user_id FROM tobevpn.broadcast_task_audience;"
            ).splitlines()
        }
        if audience != expected:
            raise RuntimeError(
                f"Audience mismatch: {len(expected)} in 0075, {len(audience)} in 1069"
            )
        logging.info("Available tasks audience preserved %d members", len(audience))
        output = lab.docker(
            "run",
            "--rm",
            "-i",
            *options,
            "-e",
            f"PILOT_AUDIENCE_COUNT={len(audience)}",
            "--entrypoint",
            "python",
            "remnashop-migration-api:1.2.1",
            "-",
            data=(HERE / "probe.py").read_bytes(),
        )
        if not output.endswith(b"OK\n"):
            raise RuntimeError("Delivery checks incomplete")
        logging.info(output.decode().strip())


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
        verify(target, source_audience(source))


if __name__ == "__main__":
    main()

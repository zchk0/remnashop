"""Compare the audited backup with the live panel through the read-only users stream."""

import argparse
import json
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

import httpx
import rehearse as lab

SUBSCRIPTIONS = b"""
SELECT json_build_object(
    'id', s.id, 'user_id', s.user_id, 'telegram_id', u.telegram_id,
    'panel_id', s.panel_user_id, 'uuid', s.user_remna_id, 'url', s.url,
    'status', s.status, 'expire_at', s.expire_at,
    'current', s.id IS NOT DISTINCT FROM u.current_subscription_id
)
FROM subscriptions s JOIN users u ON u.id = s.user_id
ORDER BY s.id;
"""


def load_subscriptions(archive: Path) -> list[dict]:
    body = lab.shop_section(archive)
    with lab.database("source") as source, lab.timed("Read subscriptions from snapshot 0075"):
        lab.sql(source, body)
        lab.require_schema(source, "0075", 37)
        rows = [json.loads(line) for line in lab.sql(source, SUBSCRIPTIONS).splitlines()]
    if (len(rows), sum(row["current"] for row in rows)) not in {(3581, 3153), (3739, 3294)}:
        raise ValueError("Unexpected subscription counts in the audited backup")
    return rows


def read_users(panel: str, token: str) -> Iterator[dict]:
    with httpx.Client(
        base_url=panel,
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=False,
        timeout=25,
        trust_env=False,
    ) as client:
        cursor = 0
        while True:
            try:
                response = client.get("/api/users/stream", params={"size": 250, "cursor": cursor})
            except httpx.RequestError as error:
                reason = type(error).__name__
                raise RuntimeError(f"Panel users stream unavailable ({reason})") from None
            if response.status_code != 200:
                raise RuntimeError(f"GET /api/users/stream returned HTTP {response.status_code}")
            page = response.json()["response"]
            rows = page["users"]
            last_id = cursor
            for row in rows:
                identifier = row["id"]
                if type(identifier) is not int or identifier <= last_id:
                    raise ValueError("Panel stream does not advance by ascending numeric ID")
                last_id = identifier
                yield row
            if not page["hasMore"]:
                return
            next_cursor = int(page["nextCursor"])
            if not rows or next_cursor < last_id:
                raise ValueError("Panel stream returned an invalid cursor")
            cursor = next_cursor
            sleep(0.15)


def link_code(row: dict) -> str:
    path = urlsplit(row["url"]).path.rstrip("/")
    return path.rsplit("/", 1)[-1]


def as_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def compare_current(current: list[dict], by_id: dict) -> dict:
    current_counts = Counter()
    for row in current:
        user = by_id.get(row["panel_id"])
        if user is None:
            current_counts["numeric_id_absent"] += 1
            current_counts[f"absent_snapshot_{row['status']}"] += 1
            continue
        current_counts["numeric_id_present"] += 1
        if user["telegramId"] is None:
            current_counts["telegram_id_absent_in_panel"] += 1
        elif user["telegramId"] == row["telegram_id"]:
            current_counts["telegram_id_matches"] += 1
        else:
            current_counts["telegram_id_differs"] += 1
        if user["shortUuid"] and user["shortUuid"] == link_code(row):
            current_counts["subscription_link_code_matches"] += 1
        else:
            current_counts["subscription_link_code_differs"] += 1
        if user["status"] != row["status"]:
            current_counts["status_differs_from_snapshot"] += 1
            current_counts[f"status_{row['status']}_to_{user['status']}"] += 1
        old_expiry = as_utc(row["expire_at"])
        live_expiry = as_utc(user["expireAt"])
        delta = (live_expiry - old_expiry).total_seconds()
        if abs(delta) >= 1:
            current_counts["expiry_differs_from_snapshot"] += 1
            current_counts["expiry_later_in_panel" if delta > 0 else "expiry_earlier_in_panel"] += 1
    return {"snapshot_rows": len(current), **current_counts}


def compare_historical(historical: list[dict], numeric_ids, by_contact, by_code, by_uuid) -> dict:
    historical_counts = Counter()
    for row in historical:
        historical_counts[f"snapshot_{row['status']}"] += 1
        matches = set(by_code[link_code(row)]) | set(by_uuid[row["uuid"]])
        contacts = by_contact[row["telegram_id"]]
        if len(matches) == 1:
            panel_id, contact = next(iter(matches))
            if contact is not None and contact == row["telegram_id"]:
                historical_counts["same_contact_and_link_or_uuid"] += 1
                historical_counts["also_a_current_numeric_id"] += panel_id in numeric_ids
            else:
                historical_counts["link_or_uuid_without_contact_confirmation"] += 1
        elif matches:
            historical_counts["conflicting_link_or_uuid"] += 1
        elif contacts:
            historical_counts["contact_only"] += 1
        else:
            historical_counts["no_live_candidate"] += 1
    return {"snapshot_rows": len(historical), **historical_counts}


def compare(subscriptions: list[dict], users: Iterator[dict]) -> dict:
    by_id = {}
    by_contact = defaultdict(list)
    by_code = defaultdict(list)
    by_uuid = defaultdict(list)
    current = [row for row in subscriptions if row["current"]]
    historical = [row for row in subscriptions if row["panel_id"] is None]
    numeric_ids = {row["panel_id"] for row in current}
    telegram_ids = {row["telegram_id"] for row in historical} - {None}
    old_codes = {link_code(row) for row in historical} - {""}
    old_uuids = {row["uuid"] for row in historical} - {None}
    total = 0
    includes_user_uuid = False
    device_trials = linked_device_trials = 0
    for row in users:
        total += 1
        identifier = row["id"]
        if re.fullmatch(r"app_[0-9a-f]{32}", row["username"]):
            device_trials += 1
            linked_device_trials += identifier in numeric_ids
        if identifier in numeric_ids:
            by_id[identifier] = {
                key: row.get(key) for key in ("telegramId", "shortUuid", "status", "expireAt")
            }
        contact = row.get("telegramId")
        if contact in telegram_ids:
            by_contact[contact].append(identifier)
        code = row.get("shortUuid")
        if code in old_codes:
            by_code[code].append((identifier, contact))
        user_uuid = row.get("uuid")
        includes_user_uuid |= bool(user_uuid)
        if user_uuid in old_uuids:
            by_uuid[user_uuid].append((identifier, contact))

    return {
        "live_panel_rows": total,
        "live_tobevpn_device_trials": device_trials,
        "device_trials_among_current_snapshot_ids": linked_device_trials,
        "panel_exposes_legacy_user_uuid": includes_user_uuid,
        "current": compare_current(current, by_id),
        "historical_without_numeric_id": compare_historical(
            historical, numeric_ids, by_contact, by_code, by_uuid
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("panel", help="HTTPS origin of the Remnawave API")
    args = parser.parse_args()
    panel = urlsplit(args.panel)
    if (
        panel.scheme != "https"
        or not panel.hostname
        or panel.username is not None
        or panel.path not in {"", "/"}
        or panel.query
        or panel.fragment
    ):
        parser.error("panel must be an HTTPS origin without credentials or a path")
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    subscriptions = load_subscriptions(args.archive)
    token = getpass("Remnawave read-only token: ").strip()
    if not token:
        parser.error("A read-only API token is required")
    result = compare(subscriptions, read_users(args.panel, token))
    print(json.dumps(result, indent=2, sort_keys=True))  # noqa: T201


if __name__ == "__main__":
    main()

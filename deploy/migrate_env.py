"""Build the 1.2.1 .env from a legacy shop without touching running containers."""

import argparse
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from prepare_env import GENERATED, validate_legacy_key

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "v1.2.1-zchk0"
DOMAIN = re.compile(r"(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}")
REQUIRED = (
    "APP_DOMAIN",
    "APP_CRYPT_KEY",
    "BOT_TOKEN",
    "BOT_SECRET_TOKEN",
    "BOT_OWNER_ID",
    "REMNAWAVE_HOST",
    "REMNAWAVE_TOKEN",
    "REMNAWAVE_WEBHOOK_SECRET",
)
OPTIONAL = (
    "REMNAWAVE_CADDY_TOKEN",
    "REMNAWAVE_CF_CLIENT_ID",
    "REMNAWAVE_CF_CLIENT_SECRET",
    "REMNAWAVE_COOKIE",
    "BOT_SUPPORT_USERNAME",
    "BOT_SUPPORT_URL",
    "BOT_WEBHOOK_DOMAIN",
    "TOBEVPN_FCM_SERVICE_ACCOUNT_JSON",
    "TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB",
)
LEGACY = (
    REQUIRED
    + OPTIONAL
    + (
        "APP_VALUTIX_REPORT_TOKEN",
        "TELEGRAM_WEBHOOK_DOMAIN",
        "REMNAWAVE_API_VERSION",
        "TOBEVPN_ENABLED",
        "BOT_PROXY_URL",
        "BOT_MINI_APP",
    )
)


def compose(path, spec):
    # Compose is the dotenv parser. Never source the old file or expose parser diagnostics.
    clean = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "HOME",
            "USERPROFILE",
            "SYSTEMROOT",
            "APPDATA",
            "LOCALAPPDATA",
            "TEMP",
            "TMP",
            "PROGRAMFILES",
            "PROGRAMDATA",
            "DOCKER_CONFIG",
            "XDG_RUNTIME_DIR",
        }
    }
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(path),
            "-p",
            "remnashop-121",
            "-f",
            "-",
            "--profile",
            "admin-api",
            "config",
            "--format",
            "json",
        ],
        cwd=path.parent,
        input=spec,
        capture_output=True,
        timeout=60,
        env=clean,
    )
    if result.returncode or b"is not set" in result.stderr:
        raise ValueError("Docker Compose could not resolve the configuration")
    return json.loads(result.stdout)["services"]


def read_fields(path, fields, *, with_escape=False):
    mapping = {k: "$" + "{" + k + "-}" for k in fields}
    mapping["DOLLAR_PROBE"] = "$$"
    spec = {"services": {"reader": {"image": "scratch", "environment": mapping}}}
    values = compose(path, json.dumps(spec).encode())["reader"]["environment"]
    # Compose versions differ in whether config re-escapes dollars for reuse.
    marker = values.pop("DOLLAR_PROBE")
    if marker not in ("$", "$$"):
        raise ValueError("Unexpected Compose interpolation")
    decoded = {k: v.replace(marker, "$") for k, v in values.items()}
    return (decoded, marker) if with_escape else decoded


def settings(path):
    validate_legacy_key(path.read_bytes())
    old = read_fields(path, LEGACY)
    missing = [k for k in REQUIRED if old[k].strip().lower() in ("", "change_me")]
    if missing:
        raise ValueError("Missing or placeholder fields: " + ", ".join(missing))
    if old["REMNAWAVE_API_VERSION"] != "3":
        raise ValueError("Expected REMNAWAVE_API_VERSION=3")
    if old["TOBEVPN_ENABLED"].lower() not in ("1", "true", "yes", "on"):
        raise ValueError("This stack requires TOBEVPN_ENABLED=true")
    if old["BOT_PROXY_URL"]:
        raise ValueError("BOT_PROXY_URL needs a separate Telegram routing review")
    values = {k: old[k] for k in REQUIRED + OPTIONAL}
    values["BOT_WEBHOOK_DOMAIN"] = (
        old["BOT_WEBHOOK_DOMAIN"] or old["TELEGRAM_WEBHOOK_DOMAIN"]
    )
    for field in ("APP_DOMAIN", "BOT_WEBHOOK_DOMAIN"):
        if (values[field] or field == "APP_DOMAIN") and not DOMAIN.fullmatch(
            values[field]
        ):
            raise ValueError("Expected a bare domain in " + field)
    if not re.fullmatch(r"[1-9][0-9]*", old["BOT_OWNER_ID"]):
        raise ValueError("Invalid BOT_OWNER_ID")
    if not re.fullmatch(r"[0-9]+:[\w-]+", old["BOT_TOKEN"], re.ASCII):
        raise ValueError("Invalid BOT_TOKEN")
    if not (old["BOT_SUPPORT_USERNAME"] or old["BOT_SUPPORT_URL"]):
        raise ValueError("Set BOT_SUPPORT_USERNAME or BOT_SUPPORT_URL")
    if old["BOT_SUPPORT_URL"] and not old["BOT_SUPPORT_URL"].startswith("https://"):
        raise ValueError("Expected HTTPS in BOT_SUPPORT_URL")
    if old["BOT_SUPPORT_USERNAME"].lower() == "change_me":
        raise ValueError("Invalid BOT_SUPPORT_USERNAME")
    hosts = [h.strip().rstrip("/") for h in old["REMNAWAVE_HOST"].split(",")]
    for h in hosts:
        try:
            u = urlsplit(h if "://" in h else "//" + h)
            valid = (
                u.hostname
                and u.scheme in ("", "http", "https")
                and u.username is None
                and not (u.query or u.fragment or u.path)
                and u.port != 0
                and not any(c.isspace() for c in h)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Invalid REMNAWAVE_HOST")
    values["REMNAWAVE_HOST"] = hosts[0]
    values["DEVICE_REMNAWAVE_HOST"] = ",".join(hosts)
    values["VALUTIX_REPORT_TOKEN"] = old["APP_VALUTIX_REPORT_TOKEN"]
    values["TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB"] = (
        old["TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB"] or "0"
    )
    if not re.fullmatch(r"[0-9]+", values["TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB"]):
        raise ValueError("Invalid TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB")
    fcm = old["TOBEVPN_FCM_SERVICE_ACCOUNT_JSON"]
    if fcm:
        try:
            account = json.loads(fcm)
            if not isinstance(account, dict) or not all(
                account.get(k) for k in ("project_id", "client_email", "private_key")
            ):
                raise ValueError
        except ValueError:
            raise ValueError("Invalid TOBEVPN_FCM_SERVICE_ACCOUNT_JSON") from None
        values["TOBEVPN_FCM_SERVICE_ACCOUNT_JSON"] = json.dumps(
            account, separators=(",", ":")
        )
    if len(hosts) > 1:
        print("Multiple panel hosts. API and ToBeVPN retain the ordered list.")
    if old["BOT_MINI_APP"]:
        print("BOT_MINI_APP requires review in the Telegram settings step.")
    return {"FORK_RELEASE": RELEASE, "PLATEGA_AUTOPAY": "0", **values}


def render(values):
    lines = ["# Generated by migrate.sh prepare. Keep private."]
    for name, value in values.items():
        if any(c in value for c in "\r\n\0"):
            raise ValueError("Unsupported multiline field: " + name)
        lines.append(name + "='" + value.replace("'", "\\'") + "'")
    return ("\n".join(lines) + "\n").encode()


def check(path, expected, root):
    actual, marker = read_fields(path, expected, with_escape=True)
    changed = [k for k in expected if actual[k] != expected[k]]
    if changed:
        raise ValueError(
            "Configuration differs; nothing overwritten: " + ", ".join(changed)
        )
    for variant in ("external", "internal"):
        spec = (root / f"docker-compose.prod.{variant}.yml").read_bytes()
        services = compose(path, spec)
        for service in services.values():
            for name, value in service.get("environment", {}).items():
                if isinstance(value, str):
                    service["environment"][name] = value.replace(marker, "$")
        api = services["api"]["environment"]
        device = services["tobevpn"]["environment"]
        if (
            api["DATABASE_HOST"] != "rs121-db"
            or api["DATABASE_NAME"] != "remnashop_121"
            or api["REDIS_HOST"] != "rs121-cache"
            or device["REDIS_NAME"] != "9"
            or services["api"]["image"] != "ghcr.io/zchk0/remnashop:" + RELEASE
            or api["PILOT_DEVICE_KEY"] != expected["DEVICE_BRIDGE_KEY"]
            or device["PILOT_DEVICE_KEY"] != api["PILOT_DEVICE_KEY"]
            or api["VALUTIX_REPORT_TOKEN"] != expected["VALUTIX_REPORT_TOKEN"]
            or api["REMNAWAVE_HOST"] != expected["REMNAWAVE_HOST"]
            or api["REMNAWAVE_HOSTS"] != expected["DEVICE_REMNAWAVE_HOST"]
            or device["REMNAWAVE_HOST"] != expected["DEVICE_REMNAWAVE_HOST"]
            or any(
                device[k] != expected[k]
                for k in REQUIRED + OPTIONAL
                if k not in ("REMNAWAVE_HOST", "BOT_WEBHOOK_DOMAIN")
            )
        ):
            raise ValueError("Unexpected service configuration in " + variant)


def prepare(source, root=ROOT, dry_run=False):
    target = root / ".env"
    if target.is_symlink() or source.resolve() == target.resolve():
        raise ValueError("Expected separate source and destination files")
    values = settings(source)
    if target.exists():
        if not target.is_file() or (
            os.name == "posix" and stat.S_IMODE(target.stat().st_mode) & 0o077
        ):
            raise ValueError("Expected a private regular destination .env (0600)")
        keys = read_fields(target, GENERATED)
        if len(set(keys.values())) != len(GENERATED) or any(
            len(v) < 32 or v == values["APP_CRYPT_KEY"] for v in keys.values()
        ):
            raise ValueError("Check existing database, Redis, JWT and device secrets")
        check(target, {**values, **keys}, root)
        return "Existing .env verified; no changes."
    values.update({k: secrets.token_hex(32) for k in GENERATED})
    with tempfile.TemporaryDirectory(dir=root, prefix=".env.prepare-") as tmp:
        path = Path(tmp) / "candidate"
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as stream:
            stream.write(render(values))
            stream.flush()
            os.fsync(stream.fileno())
        check(path, values, root)
        if dry_run:
            return "Preflight passed; no .env installed."
        os.link(path, target)
    return "Created .env. Both Compose variants validated. No services started."


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("/opt/remnashop/.env"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        print(prepare(args.source.absolute(), dry_run=args.dry_run))
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        UnicodeError,
        json.JSONDecodeError,
    ):
        parser.exit(
            1, "Preparation failed. Check source, permissions and Docker Compose.\n"
        )
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")

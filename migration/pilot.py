"""Run a local, isolated 1.2.1 lab. No fork .env or production services required."""

import argparse
import base64
import getpass
import hashlib
import json
import logging
import os
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent
PROJECT = "remnashop-migration-121"
SECRETS = Path.home() / ".remnashop-migration" / "1.2.1.env"
URL = "http://127.0.0.1:15000"
logger = logging.getLogger("pilot")
KEYS = (
    "CRYPT_KEY",
    "JWT",
    "DB_PASSWORD",
    "CACHE_PASSWORD",
    "PANEL_TOKEN",
    "PANEL_DB",
    "PANEL_SECRET",
    "METRICS",
    "HOOK",
)


def panel_certificate() -> None:
    # Private, short-lived test certificate. Never add this to a system trust store.
    filename = SECRETS.with_suffix(".pem")
    if filename.exists():
        current = x509.load_pem_x509_certificate(filename.read_bytes())
        if current.not_valid_after_utc <= datetime.now(timezone.utc):
            sys.exit(f"Expired local TLS certificate. Move {filename} aside and rerun up.")
        return
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    with filename.open("xb") as out:
        filename.chmod(0o600)
        out.write(cert.public_bytes(serialization.Encoding.PEM))
        out.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )


def prepare(create: bool) -> None:
    if not SECRETS.exists() and create:
        # Never silently change keys for an existing database.
        existing = subprocess.check_output(
            [
                "docker",
                "volume",
                "ls",
                "-q",
                "--filter",
                f"label=com.docker.compose.project={PROJECT}",
            ],
            text=True,
        )
        if existing.strip():
            sys.exit(f"Existing pilot volumes. Restore {SECRETS} before continuing.")
        SECRETS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with SECRETS.open("x", encoding="ascii") as out:
            SECRETS.chmod(0o600)
            for name in KEYS:
                value = secrets.token_hex(32)
                if name == "CRYPT_KEY":
                    value = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
                elif name == "PANEL_TOKEN":
                    value = "pilot-pending-setup"
                out.write(f"RSP_{name}={value}\n")
    if not SECRETS.is_file():
        sys.exit(f"Missing {SECRETS}. Run init first.")


def compose(*args: str, capture: bool = False, stdin: str | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "RSP_"))}
    secret = next(
        row.split("=", 1)[1]
        for row in SECRETS.read_text(encoding="ascii").splitlines()
        if row.startswith("RSP_HOOK=")
    )
    env["RSP_DEVICE_KEY"] = hashlib.sha256(("pilot-devices:" + secret).encode()).hexdigest()
    digest = hashlib.sha256()
    for path in sorted((ROOT / "tobevpn").iterdir()):
        if path.suffix in {".py", ".sql"}:
            digest.update(path.read_bytes())
    env["RSP_DEVICE_VERSION"] = digest.hexdigest()
    env["RSP_CERT"] = SECRETS.with_suffix(".pem").as_posix()
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            PROJECT,
            "--env-file",
            str(SECRETS),
            "--file",
            str(ROOT / "compose.yaml"),
            "--profile",
            "panel",
            *args,
        ],
        cwd=ROOT,
        input=stdin,
        env=env,
        check=True,
        encoding="utf-8",
        stdout=subprocess.PIPE if capture else None,
    )
    return (proc.stdout or "").strip()


def connect_panel() -> None:
    # Only a key issued by the local panel with read access to hosts and system stats.
    token = getpass.getpass("Local Remnawave API token: ").strip()
    save_panel_token(token)


def save_panel_token(token: str) -> None:
    if not token or any(not c.isascii() or not (c.isalnum() or c in "._-") for c in token):
        sys.exit("Unexpected panel token format")
    verify_panel(token)
    raw = SECRETS.read_text(encoding="ascii")
    old = next(line for line in raw.splitlines() if line.startswith("RSP_PANEL_TOKEN="))
    tmp = SECRETS.with_suffix(".tmp")
    with tmp.open("x", encoding="ascii") as out:
        tmp.chmod(0o600)
        out.write(raw.replace(old, "RSP_PANEL_TOKEN=" + token))
    tmp.replace(SECRETS)


def verify_panel(token: str = "") -> None:
    script = """
import os,sys,urllib.request,json
token=sys.stdin.read().strip() or os.environ['REMNAWAVE_TOKEN']
for path in ('hosts','system/stats'):
    url=os.environ['REMNAWAVE_HOST'].rstrip('/')+'/api/'+path
    req=urllib.request.Request(url,
        headers={'Authorization':'Bearer '+token})
    with urllib.request.urlopen(req,timeout=10) as res:
        if 'response' not in json.load(res): sys.exit('Invalid response from local panel')
"""
    compose("exec", "-T", "api", "python", "-c", script, stdin=token)
    logger.info("Local Remnawave hosts and system stats OK")


def check_dashboard() -> None:
    http = build_opener(ProxyHandler({}))
    for endpoint in ["/readyz", "/api/v1/auth/status", "/api/config", "/"]:
        with http.open(URL + endpoint, timeout=12) as result:
            data = result.read()
            if endpoint == "/" and b"<html" not in data.lower():
                sys.exit("Dashboard HTML missing")
            if endpoint == "/readyz" and json.loads(data).get("status") != "ready":
                sys.exit("API not ready")
            if endpoint == "/api/config" and "success" not in json.loads(data):
                sys.exit("Missing ToBeVPN config")
            if endpoint == "/api/v1/auth/status":
                body = json.loads(data)
                status = body.get("response", body)
                if not any(k in status for k in ("is_register_allowed", "isRegisterAllowed")):
                    sys.exit("Missing first-run status")
            logger.info(f"{endpoint} HTTP {result.status}")


def check() -> None:
    services = set(compose("config", "--services", capture=True).splitlines())
    running = set(compose("ps", "--services", "--status", "running", capture=True).splitlines())
    if services - running:
        sys.exit(f"Missing services: {sorted(services - running)}")
    statuses = compose("ps", "--format", "json", capture=True)
    for row in statuses.splitlines():
        status = json.loads(row)
        if status["Service"] in services and status.get("Health") not in ("healthy", "", None):
            sys.exit(f"Service {status['Service']}: {status['Health']}")
    sql = "SELECT version_num FROM alembic_version"
    version = compose(
        "exec", "-T", "db", "psql", "-XAt", "-U", "pilot", "-d", "pilot", "-c", sql, capture=True
    )
    if version != "1069":
        sys.exit(f"Unexpected pilot revision: {version}")
    build = compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        "from app.__version__ import __version__;print(__version__)",
        capture=True,
    )
    if build != "1.2.1":
        sys.exit(f"Unexpected server version: {build}")
    check_dashboard()
    bridge_probe = """
import os, uuid, httpx
payload = {"telegram_id":1, "token":"probe_"+uuid.uuid4().hex}
url = "http://tobevpn:8010/internal/device-start"
with httpx.Client(timeout=10,trust_env=False) as client:
    assert client.post(url,json=payload).status_code==403
    response=client.post(url,json=payload,
        headers={"Authorization":"Bearer "+os.environ["PILOT_DEVICE_KEY"]})
    assert response.status_code==200 and response.json()=={}
"""
    compose("exec", "-T", "telegram", "python", "-c", bridge_probe)
    logger.info("Private Telegram device bridge OK")
    if "RSP_PANEL_TOKEN=pilot-pending-setup" in SECRETS.read_text(encoding="ascii"):
        logger.warning("Panel running separately. Use connect after issuing a local panel token.")
    else:
        verify_panel()
    logger.info(f"{len(services)} services running, database {version}, dashboard {URL}")


def build_devices() -> None:
    backend = ROOT.parent / "backend"
    for variant, suffix in (("api", ""), ("telegram", "-telegram")):
        dockerfile = (
            f"FROM ghcr.io/remnashop/remnashop:v1.2.1{suffix}\n"
            "COPY app ./app\nCOPY assets ./assets\n"
        )
        subprocess.run(
            [
                "docker",
                "build",
                "-q",
                "-t",
                f"remnashop-migration-{variant}:1.2.1",
                "-f",
                "-",
                str(backend),
            ],
            input=dockerfile.encode("ascii"),
            check=True,
        )
    subprocess.run(
        ["docker", "build", "-q", "-t", "remnashop-migration-fork:0075", "-"],
        input=b"FROM ghcr.io/zchk0/remnashop@sha256:5d75318ec56cfdf2a528e4ebac9d04063daca6a318ef7f987cba24cd7143a881\n",
        check=True,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["connect", "init", "up", "check", "ps", "stop", "down"])
    action = parser.parse_args().command
    prepare(action in ("init", "up"))
    if action in ("init", "up", "connect"):
        panel_certificate()
    if action == "init":
        compose("config", "--quiet")
        logger.info(f"Configuration ready. Keep the keys in {SECRETS}")
    elif action in ("up", "connect"):
        build_devices()
        if action == "connect":
            connect_panel()
        compose("up", "-d", "--wait", "--wait-timeout", "480")
        # Compose keeps an existing proxy when only its mounted configuration changed.
        compose("exec", "-T", "proxy", "nginx", "-t")
        compose("exec", "-T", "proxy", "nginx", "-s", "reload")
        check()
    elif action == "check":
        check()
    else:
        compose(action)


if __name__ == "__main__":
    main()

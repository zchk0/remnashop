"""Verify dashboard data and the built UI on the isolated 1.2.1 rehearsal."""

import argparse
import base64
import json
import logging
import mimetypes
import os
import secrets
import shutil
import subprocess
import tempfile
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import rehearse as lab
from check_tobevpn import isolated_services

from pilot import build_devices

HERE = Path(__file__).resolve().parent / "admin"
API = "remnashop-migration-api:1.2.1"
RELAY = """
import base64, http.client, json, sys
method, path, headers, body = json.load(sys.stdin)
conn = http.client.HTTPConnection("127.0.0.1", 5000, timeout=30)
conn.request(method, path, body=base64.b64decode(body), headers=headers)
response = conn.getresponse()
body = base64.b64encode(response.read()).decode()
print(json.dumps([response.status, response.getheaders(), body]))
"""
READY = """
import time, urllib.error, urllib.request
for _ in range(60):
    try:
        with urllib.request.urlopen("http://127.0.0.1:5000/readyz", timeout=1) as response:
            if response.status == 200:
                break
    except (OSError, urllib.error.URLError):
        time.sleep(1)
else:
    raise SystemExit(1)
"""


def verify_timezone_import(source: str, target: str) -> None:
    rows = lab.sql(source, lab.sql_file("export-catalog.sql"))
    field = b'"timezone": "UTC"'
    if rows.count(field) != 1:
        raise RuntimeError("Unexpected timezone in pinned snapshot")
    for zone, expected in ((b"Asia/Novosibirsk", b"Asia/Novosibirsk"), (b"Unknown/Zone", b"UTC")):
        simulation = lab.catalog_sql(rows.replace(field, b'"timezone": "' + zone + b'"'))
        assert b"COMMIT;" in simulation
        simulation = simulation.replace(
            b"COMMIT;", b"SELECT timezone FROM public.shop_settings;\nROLLBACK;"
        )
        if lab.sql(target, simulation).splitlines()[-1] != expected:
            raise RuntimeError("Timezone import mismatch")
    logging.info("Timezone import preserved Asia/Novosibirsk and fell back to UTC for invalid data")


@contextmanager
def relay(api: str, dist: Path):
    root = dist.resolve()

    class Handler(BaseHTTPRequestHandler):
        def forward(self):
            name = self.path.split("?", 1)[0]
            if self.command == "GET" and name.startswith("/assets/"):
                asset = (root / name.lstrip("/")).resolve()
                if asset.is_relative_to(root / "assets") and asset.is_file():
                    data = asset.read_bytes()
                    self.send_response(200)
                    mime = (
                        "text/javascript"
                        if asset.suffix == ".js"
                        else mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                    )
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    with suppress(ConnectionError):
                        self.end_headers()
                        self.wfile.write(data)
                    return
            headers = dict(self.headers.items())
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            payload = json.dumps(
                [self.command, self.path, headers, base64.b64encode(body).decode()]
            ).encode()
            status, received, content = json.loads(
                lab.docker("exec", "-i", api, "python", "-c", RELAY, data=payload)
            )
            data = base64.b64decode(content)
            self.send_response(status)
            for name, value in received:
                if name.lower() not in {"content-length", "connection", "transfer-encoding"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            with suppress(ConnectionError):
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = forward  # noqa: N815

        def log_message(self, *_):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def verify_browser(options, dist: Path, credentials: dict[str, str], browser: Path) -> None:
    api = (
        lab.docker(
            "run",
            "--rm",
            "-d",
            *options,
            "-e",
            "APP_HOST=127.0.0.1",
            "-e",
            "APP_SECURE_COOKIES=false",
            "-v",
            f"{dist.as_posix()}:/opt/remnashop/frontend/dist:ro",
            "--entrypoint",
            "python",
            API,
            "-m",
            "app.api",
        )
        .decode()
        .strip()
    )
    try:
        lab.docker("exec", api, "python", "-c", READY)
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("Node.js is required for the browser checks")
        with (
            relay(api, dist) as origin,
            tempfile.TemporaryDirectory(prefix="rs-admin-browser-") as tmp,
        ):
            subprocess.run(
                [
                    node,
                    "--experimental-websocket",
                    str(HERE / "browser.mjs"),
                    origin,
                    str(browser),
                    tmp,
                ],
                input=json.dumps(credentials),
                text=True,
                timeout=300,
                env=os.environ.copy(),
                check=True,
            )
    finally:
        lab.docker("stop", "-t", "2", api)


def verify_admin(target: str, dist: Path | None, browser: Path | None) -> None:
    credentials = {"login": "pilot-dash-check", "password": "Pilot7-" + secrets.token_urlsafe(24)}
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
        args = [
            "run",
            "--rm",
            "-i",
            *options,
            "-e",
            "PILOT_DASHBOARD_LOGIN=" + credentials["login"],
            "-e",
            "PILOT_DASHBOARD_PASSWORD=" + credentials["password"],
            "--entrypoint",
            "python",
            API,
            "-",
        ]
        result = lab.docker(*args, data=(HERE / "probe.py").read_bytes())
        if not result.endswith(b"OK\n"):
            raise RuntimeError("Dashboard data probe did not finish")
        logging.info(result.decode().strip())
        if dist and browser:
            verify_browser(options, dist, credentials, browser)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--frontend-dist", type=Path)
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    if (args.frontend_dist is None) != (args.browser is None):
        parser.error("--frontend-dist and --browser must be used together")
    if args.frontend_dist and not (args.frontend_dist / "index.html").is_file():
        parser.error("--frontend-dist must point at the built dashboard")
    archive = args.archive
    body = lab.shop_section(archive)
    build_devices()
    with lab.database("source") as source, lab.database("target") as target:
        lab.prepare_pair(source, target, body)
        verify_timezone_import(source, target)
        lab.import_catalog(source, target, False)
        lab.import_data(source, target, archive, False)
        verify_admin(target, args.frontend_dist, args.browser)


if __name__ == "__main__":
    main()

"""Exercise the production stack on a disposable offline network with local images."""

import base64
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
project = "test532-" + secrets.token_hex(6)
images = {
    "api": "rs532-api:check",
    "telegram": "remnashop-fork-telegram:5.3.1",
    "tobevpn": "rs532-device:check",
}
values = {
    "FORK_RELEASE": "v1.2.1-local",
    "FORK_HTTP_PORT": "15932",
    "APP_DOMAIN": "shop.example.org",
    "REMNAWAVE_HOST": "http://panel:3000",
    "APP_CRYPT_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "BOT_OWNER_ID": "1",
    "BOT_SUPPORT_USERNAME": "test_support",
    "BOT_TOKEN": "1234:offline-placeholder",
}
for key in (
    "APP_JWT_SECRET",
    "DEVICE_BRIDGE_KEY",
    "DATABASE_PASSWORD",
    "REDIS_PASSWORD",
    "REMNAWAVE_TOKEN",
    "REMNAWAVE_WEBHOOK_SECRET",
    "BOT_SECRET_TOKEN",
):
    values[key] = secrets.token_hex(32)

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)
    (path / "deploy").mkdir()
    shutil.copy(ROOT / "deploy/shop.conf", path / "deploy/shop.conf")
    shutil.copy(ROOT / "deploy/private.yml", path / "deploy/private.yml")
    shutil.copy(ROOT / "docker-compose.caddy.yml", path / "docker-compose.caddy.yml")
    for mode in ("internal", "external"):
        file = f"docker-compose.prod.{mode}.yml"
        shutil.copy(ROOT / file, path / file)
        cmd = ["docker", "compose", "-p", project, "-f", file]

        def run(*args, capture=True):
            return subprocess.run(
                cmd + list(args),
                cwd=path,
                env=env,
                check=True,
                stdout=subprocess.PIPE if capture else None,
                text=True,
            ).stdout

        env = {
            **{
                k: v
                for k, v in os.environ.items()
                if not k.startswith(
                    (
                        "COMPOSE_",
                        "REMNAWAVE_",
                        "TOBEVPN_",
                        "BOT_",
                        "APP_",
                        "PLATEGA_",
                        "VALUTIX_",
                        "DATABASE_",
                        "WORKER_",
                    )
                )
            },
            **values,
            "COMPOSE_PROFILES": "",
        }
        config = json.loads(run("--profile", "admin-api", "config", "--format", "json"))
        closed = json.loads(
            run(
                "-f",
                "docker-compose.caddy.yml",
                "-f",
                "deploy/private.yml",
                "config",
                "--format",
                "json",
            )
        )
        assert (
            "remnashop-121-gateway"
            in closed["services"]["gateway"]["networks"]["caddy"]["aliases"]
        )
        for name in ("api", "device-init", "migrate", "rs121-db", "rs121-cache"):
            assert set(closed["services"][name]["networks"]) == {"private"}
        assert config["networks"]["panel"].get("external", False) == (
            mode == "internal"
        )
        assert all(
            v["name"].startswith(project + "_") for v in config["volumes"].values()
        )
        for service in config["services"].values():
            assert all(p["host_ip"] == "127.0.0.1" for p in service.get("ports", []))
        if mode == "internal":
            internal = config
        else:
            assert internal["services"] == config["services"]

    overrides = {
        "networks": {"panel": {"internal": True}, "ingress": {"internal": True}},
        "services": {},
    }
    for service in (
        "migrate",
        "device-init",
        "api",
        "tobevpn",
        "telegram",
        "worker",
        "scheduler",
    ):
        key = "tobevpn" if service == "device-init" else service
        overrides["services"][service] = {"image": images.get(key, images["api"])}
    (path / "offline.json").write_text(json.dumps(overrides))
    cmd += ["-f", "offline.json"]
    assert all(
        n.get("internal")
        for n in json.loads(run("config", "--format", "json"))["networks"].values()
    )
    try:
        run(
            "-f",
            "deploy/private.yml",
            "up",
            "-d",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "180",
            "api",
            capture=False,
        )
        assert set(run("ps", "--services", "--status", "running").split()) == {
            "rs121-db",
            "rs121-cache",
            "api",
        }
        run(
            "up",
            "-d",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "240",
            capture=False,
        )
        print(run("ps", "-a", "--format", "{{.Service}} {{.State}} {{.Health}}"))
        sql = "select version_num, version from public.alembic_version cross join tobevpn.revision"
        assert (
            run(
                "exec",
                "-T",
                "rs121-db",
                "psql",
                "-U",
                "shop121",
                "-d",
                "remnashop_121",
                "-Atc",
                sql,
            ).strip()
            == "1069|9"
        )
        idle = run(
            "exec", "-T", "gateway", "wget", "-qO-", "http://telegram:5001/health"
        )
        assert json.loads(idle)["status"] == "waiting_for_bot_token"
        probe = """
import httpx
with httpx.Client(base_url="http://gateway:8080", trust_env=False, timeout=10) as client:
    for route, expected in {
        "/": 200,
        "/readyz": 200,
        "/api/config": 200,
        "/internal/device-quotes": 404,
        "/internal/telegram-ui": 404,
        "/internal/platega-autopay": 404,
        "/api/v1/auth/bootstrap": 404,
        "/api/v1/telegram": 404,
        "/api/v1/remnawave": 400,
    }.items():
        response = (client.post(route, json={}) if route.startswith("/api/v1/")
                    else client.get(route))
        print(route, response.status_code, flush=True)
        assert response.status_code == expected
        if route == "/":
            assert "text/html" in response.headers["content-type"] and "<script" in response.text
        if route == "/api/config":
            assert "success" in response.json()
        if route == "/api/v1/telegram":
            assert response.content == client.post("http://telegram:5001" + route, json={}).content
"""
        run("exec", "-T", "api", "python", "-c", probe, capture=False)
        # A missing webhook must come from the idle Telegram service, not the dashboard.
        rendered = run("exec", "-T", "gateway", "nginx", "-T")
        assert "location = /api/v1/telegram { proxy_pass $bot; }" in rendered
        assert "set $bot http://telegram:5001;" in rendered
    except Exception:
        print(run("ps", "-a", "--format", "{{.Service}} {{.State}} {{.Health}}"))
        raise
    finally:
        run("down", "-v", "--timeout", "5", capture=False)

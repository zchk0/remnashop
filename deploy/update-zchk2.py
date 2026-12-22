"""Update the live 1069 project without re-running the 0075 cutover."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/opt/remnashop-121")
RUN = Path("/opt/remnashop-cutover")
BACKUP = RUN / "backup"
HOTFIX = Path("/root/tobevpn-quotes")
OVERLAY = RUN / "zchk2.json"
PROJECT = "remnashop-121-r1"
RELEASE = "ghcr.io/zchk0/remnashop:v1.2.1-zchk2"
MODULE = "/opt/remnashop/app/modules/transactions/api/fork_quotes.py"
QUOTE_SHA = "aa9dc13bd195454b7030c498950d3d9f1c5279efca8cd2d4df7fe514cdbdc2a5"
SUFFIX = {"api": "", "tobevpn": "-tobevpn", "telegram": "-telegram", "worker": "", "scheduler": ""}
INFRA = ("rs121-db", "rs121-cache", "gateway")


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def verify(path, digest):
    require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, f"Changed file: {path}")


def compose(extra=None):
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(ROOT),
        "-p",
        PROJECT,
        "--env-file",
        str(ROOT / ".env"),
        "-f",
        str(ROOT / "docker-compose.prod.external.yml"),
        "-f",
        str(ROOT / "docker-compose.caddy.yml"),
        "-f",
        str(BACKUP / "1069.json"),
    ]
    return cmd + (["-f", str(extra)] if extra else [])


def check_files():
    state = json.loads((RUN / "state.json").read_bytes())
    require(
        (state["phase"], state["project"], state["variant"]) == ("live", PROJECT, "external"),
        "Expected the live external 1069 project",
    )
    verify(ROOT / ".env", state["target_env"])
    verify(BACKUP / "manifest.json", state["manifest"])
    files = json.loads((BACKUP / "manifest.json").read_bytes())["files"]
    verify(BACKUP / "1069.json", files["1069.json"])
    for name in (
        "docker-compose.prod.external.yml",
        "docker-compose.caddy.yml",
        "deploy/shop.conf",
    ):
        verify(ROOT / name, files[name])
    return state["images"]


def inspect_service(name, expected, check_health=True):
    container = run(*compose(), "ps", "-aq", name)
    require(len(container.splitlines()) == 1, f"Expected one container for {name}")
    info = json.loads(run("docker", "inspect", container))[0]
    require(info["Image"] in expected, f"Unexpected image for {name}")
    if check_health:
        state = info["State"]
        require(
            state["Running"] and state.get("Health", {}).get("Status", "healthy") == "healthy",
            f"Check service {name}",
        )
    return info


def image_id(ref):
    return run("docker", "image", "inspect", "--format", "{{.Id}}", ref)


def check_hotfix():
    verify(
        HOTFIX / "quotes.yml", "f92235e9a2e0819dd00e83060d5b3e68f06650c36deaf98e9844b882a60ae2ef"
    )
    verify(HOTFIX / "fork_quotes.py", QUOTE_SHA)


def prepare(pull):
    refs = {}
    for suffix in sorted(set(SUFFIX.values())):
        tag = RELEASE + suffix
        if pull:
            subprocess.run(["docker", "pull", "--quiet", tag], check=True)
        digests = json.loads(
            run("docker", "image", "inspect", "--format", "{{json .RepoDigests}}", tag)
        )
        matches = [d for d in digests if d.startswith("ghcr.io/zchk0/remnashop@sha256:")]
        require(matches and image_id(matches[0]) == image_id(tag), "Image digest mismatch")
        refs[suffix] = matches[0]
    require(
        run(
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "sha256sum",
            refs[""],
            MODULE,
        ).split()[0]
        == QUOTE_SHA,
        "Unexpected ToBeVPN pricing module",
    )
    data = {
        "services": {
            name: {"image": refs[suffix], "pull_policy": "never"} for name, suffix in SUFFIX.items()
        }
    }
    if OVERLAY.exists():
        require(json.loads(OVERLAY.read_bytes()) == data, "Pinned zchk2 images changed")
    else:
        require(pull, "Run check first")
        with OVERLAY.open("x") as output:
            json.dump(data, output, indent=2)
    old = json.loads(run(*compose(), "config", "--format", "json"))
    new = json.loads(run(*compose(OVERLAY), "config", "--format", "json"))
    for name, service in data["services"].items():
        old["services"][name].update(service)
    require(old == new, "Compose drift beyond the five application images")
    return {name: image_id(refs[suffix]) for name, suffix in SUFFIX.items()}


def snapshot(db):
    with tempfile.NamedTemporaryFile(
        dir=RUN, prefix="before-zchk2-", suffix=".dump", delete=False
    ) as out:
        subprocess.run(
            ["docker", "exec", db, "pg_dump", "-U", "shop121", "-d", "remnashop_121", "-Fc"],
            stdout=out,
            check=True,
        )
        out.flush()
        out.seek(0)
        subprocess.run(
            ["docker", "exec", "-i", db, "pg_restore", "--file=/dev/null"], stdin=out, check=True
        )
        sys.stderr.write(f"Verified database archive: {out.name}\n")


def update(action):
    old = check_files()
    before = {name: inspect_service(name, [old[name]])["Id"] for name in INFRA}
    for name in SUFFIX:
        require(
            image_id("remnashop-recovery:" + old[name].split(":")[1]) == old[name],
            f"Missing recovery image for {name}",
        )
    if action != "status":
        check_hotfix()
    new = prepare(action == "check") if action != "rollback" else {}
    if action in ("apply", "check"):
        for name in SUFFIX:
            inspect_service(name, [old[name]])
        api = inspect_service("api", [old["api"]])
        require(
            any(
                m["Destination"] == MODULE and m["Source"] == str(HOTFIX / "fork_quotes.py")
                for m in api["Mounts"]
            ),
            "Expected the active pricing hotfix",
        )
        require(
            run("docker", "exec", api["Id"], "sha256sum", MODULE).split()[0] == QUOTE_SHA,
            "Unexpected active pricing module",
        )
        if action == "check":
            sys.stdout.write("Ready. Services unchanged.\n")
            return
        snapshot(before["rs121-db"])
    if action == "rollback":
        pins = json.loads(OVERLAY.read_bytes())["services"]
        for name in SUFFIX:
            inspect_service(name, [old[name], image_id(pins[name]["image"])], check_health=False)
    if action in ("apply", "rollback"):
        extra = OVERLAY if action == "apply" else HOTFIX / "quotes.yml"
        subprocess.run(
            [
                *compose(extra),
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--pull",
                "never",
                "--wait",
                "--wait-timeout",
                "180",
                *SUFFIX,
            ],
            check=True,
        )
    verify_running(action, old, new, before)


def verify_running(action, old, new, before):
    target = old if action == "rollback" else new
    for name in (*INFRA, *SUFFIX):
        expected = old[name] if name in INFRA else target[name]
        info = inspect_service(name, [expected])
        if name in INFRA:
            require(info["Id"] == before[name], f"Container changed: {name}")
        if name == "api":
            mounted = any(m["Destination"] == MODULE for m in info["Mounts"])
            require(mounted == (action == "rollback"), "Unexpected pricing mount")
            require(
                run("docker", "exec", info["Id"], "sha256sum", MODULE).split()[0] == QUOTE_SHA,
                "Unexpected pricing module",
            )
        sys.stdout.write(f"{name} {expected[:19]} OK\n")
    for _ in range(15):
        try:
            response = run(
                "docker",
                "exec",
                "caddy",
                "wget",
                "-qO-",
                "http://remnashop-121-gateway:8080/readyz",
            )
            if json.loads(response).get("status") == "ready":
                sys.stdout.write("Gateway ready\n")
                return
        except (subprocess.CalledProcessError, ValueError):
            pass
        time.sleep(2)
    raise SystemExit("Check gateway readiness")


if __name__ == "__main__":
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "apply", "status", "rollback"))
    args = parser.parse_args()
    require(os.geteuid() == 0, "Run on the production host as root")
    os.umask(0o077)
    with (RUN / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        update(args.action)

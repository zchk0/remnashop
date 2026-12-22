"""Prepare the existing 1069 installation for normal Compose updates."""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

OLD = Path("/opt/remnashop")
ARCHIVE = Path("/opt/remnashop-0075")
LIVE = Path("/opt/remnashop-121")
RUN = Path("/opt/remnashop-cutover")
PROJECT = "remnashop-121-r1"
IMAGE = "ghcr.io/zchk0/remnashop"
LEGACY = (
    IMAGE + "@sha256:5d75318ec56cfdf2a528e4ebac9d04063daca6a318ef7f987cba24cd7143a881"
)
APPS = ("remnashop", "remnashop-taskiq-worker", "remnashop-taskiq-scheduler")
FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def run(*cmd, cwd=None):
    return subprocess.check_output(cmd, cwd=cwd, text=True).strip()


def config(directory, *args):
    data = json.loads(
        run("docker", "compose", *args, "config", "--format", "json", cwd=directory)
    )
    return {key: value for key, value in data.items() if not key.startswith("x-")}


def legacy_file():
    files = [OLD / name for name in FILES if (OLD / name).exists()]
    require(
        len(files) == 1 and not files[0].is_symlink(),
        "Expected one legacy Compose file",
    )
    return files[0]


def pinned(content):
    rule = rb'(?m)^([ \t]*image:[ \t]*)["\x27]?(?:\$\{REMNASHOP_IMAGE:-)?ghcr\.io/zchk0/remnashop:(?:latest|v0\.10\.42-zchk0)\}?["\x27]?([ \t]*(?:#.*)?\r?)$'
    result, count = re.subn(rule, rb"\g<1>" + LEGACY.encode() + rb"\g<2>", content)
    require(count > 0, "Unknown legacy image declaration")
    return result


def pin():
    path = legacy_file()
    before = config(OLD)
    for name in APPS:
        service = before["services"][name]
        require(
            service["image"] in (IMAGE + ":latest", IMAGE + ":v0.10.42-zchk0", LEGACY),
            "Unexpected legacy image",
        )
        require(
            run("docker", "inspect", "-f", "{{.State.Status}}", name) == "exited",
            "Legacy applications must be stopped",
        )
        service["image"] = LEGACY
    content = path.read_bytes()
    if LEGACY.encode() not in content:
        with tempfile.TemporaryDirectory(dir=OLD) as temp:
            candidate = Path(temp) / path.name
            candidate.write_bytes(pinned(content))
            shutil.copymode(path, candidate)
            require(
                config(OLD, "--project-directory", str(OLD), "-f", str(candidate))
                == before,
                "Legacy configuration differs beyond the image",
            )
            backup = RUN / "legacy-compose.before-pin"
            if not backup.exists():
                with backup.open("xb") as out:
                    out.write(content)
            require(
                backup.read_bytes() == content == path.read_bytes(),
                "Legacy Compose changed",
            )
            candidate.replace(path)
    require(config(OLD) == before, "Verify legacy Compose settings")
    print("Legacy pinned: 3 services on 0.10.42. No containers changed.")


def compare(original, standard):
    require(original["name"] == standard["name"] == PROJECT, "Unexpected project")
    require(original["networks"] == standard["networks"], "Network drift")
    require(
        set(original["volumes"])
        == set(standard["volumes"])
        == {"db", "cache", "media", "logs"},
        "Volume set changed",
    )
    for key, volume in standard["volumes"].items():
        require(
            volume["external"] and volume["name"] == original["volumes"][key]["name"],
            "Volume drift: " + key,
        )
    for name, service in original["services"].items():
        if name not in ("rs121-db", "rs121-cache", "gateway"):
            suffix = {
                "telegram": "-telegram",
                "device-init": "-tobevpn",
                "tobevpn": "-tobevpn",
            }.get(name, "")
            service["image"] = IMAGE + ":latest" + suffix
    require(original["services"] == standard["services"], "Service configuration drift")


def switch(source, apply):
    pin()
    require(
        not any(k.startswith("COMPOSE_") or k == "SHOP_TAG" for k in os.environ),
        "Unset Compose overrides before switching",
    )
    require(
        not re.search(
            rb"(?m)^\s*(?:export\s+)?(?:COMPOSE_\w+|SHOP_TAG)\s*=",
            (LIVE / ".env").read_bytes(),
        ),
        "Review .env overrides before switching",
    )
    for cid in run("docker", "ps", "-q").splitlines():
        mounts = json.loads(run("docker", "inspect", "-f", "{{json .Mounts}}", cid))
        require(
            not any(
                Path(m["Source"]).is_relative_to(OLD)
                for m in mounts
                if m["Type"] == "bind"
            ),
            "Running container uses legacy directory",
        )
    require(not ARCHIVE.exists() and not ARCHIVE.is_symlink(), "Archive path occupied")
    require(
        not any((LIVE / name).exists() for name in FILES),
        "Default Compose already exists",
    )
    require(not list(LIVE.glob("*compose.override.y*ml")), "Check Compose overrides")
    before = config(
        LIVE,
        "-p",
        PROJECT,
        "-f",
        "docker-compose.prod.external.yml",
        "-f",
        "docker-compose.caddy.yml",
    )
    after = config(LIVE, "--project-directory", str(LIVE), "-f", str(source))
    compare(before, after)
    active = {}
    for name in (
        "api",
        "tobevpn",
        "telegram",
        "scheduler",
        "worker",
        "gateway",
        "rs121-db",
        "rs121-cache",
    ):
        info = json.loads(run("docker", "inspect", f"{PROJECT}-{name}-1"))[0]
        require(info["State"]["Running"], "Stopped service: " + name)
        active[name] = info["Image"]
        if name == "api":
            require(
                not any(
                    m["Destination"].endswith("/fork_quotes.py") for m in info["Mounts"]
                ),
                "Complete zchk2 update first",
            )
        for mount in after["services"][name].get("volumes", []):
            if mount["type"] == "volume":
                volume = after["volumes"][mount["source"]]["name"]
                require(
                    any(
                        m.get("Name") == volume and m["Destination"] == mount["target"]
                        for m in info["Mounts"]
                    ),
                    "Wrong live mount: " + volume,
                )
    for suffix in ("", "-telegram", "-tobevpn"):
        latest = IMAGE + ":latest" + suffix
        run("docker", "pull", "--quiet", latest)
        ids = [
            run("docker", "image", "inspect", "-f", "{{.Id}}", ref)
            for ref in (latest, IMAGE + ":v1.2.1-zchk2" + suffix)
        ]
        require(ids[0] == ids[1], "Expected latest to point at zchk2")
        for service in {
            "": ("api", "worker", "scheduler"),
            "-telegram": ("telegram",),
            "-tobevpn": ("tobevpn",),
        }[suffix]:
            require(active[service] == ids[1], f"Expected zchk2 on {service}")
    if not apply:
        print("Ready for switch. No services changed.")
        return
    target = LIVE / "docker-compose.yml"
    with target.open("xb") as out:
        out.write(source.read_bytes())
    try:
        require(config(LIVE) == after, "Unexpected default Compose configuration")
        OLD.rename(ARCHIVE)
        try:
            OLD.symlink_to(LIVE, target_is_directory=True)
        except BaseException:
            ARCHIVE.rename(OLD)
            raise
    except BaseException:
        target.unlink()
        raise
    print("Standard Compose enabled. No containers changed.")


if __name__ == "__main__":
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pin", "check", "switch"))
    args = parser.parse_args()
    os.umask(0o077)
    require(
        os.geteuid() == 0 and not OLD.is_symlink() and not LIVE.is_symlink(),
        "Check paths and user",
    )
    with (RUN / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads((RUN / "state.json").read_bytes())
        require(
            (state["phase"], state["project"], state["variant"])
            == ("live", PROJECT, "external"),
            "Unexpected live project",
        )
        if args.action == "pin":
            pin()
        else:
            switch(
                Path(__file__).resolve().with_name("docker-compose.yml"),
                args.action == "switch",
            )

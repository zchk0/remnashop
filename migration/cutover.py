"""One maintenance window on the zchk Docker host. Never delete or overwrite a database."""

import argparse
import re
import hashlib
import json
import logging
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import recovery as kit
from recovery import ROOT, check_legacy, lab, migrate_env, stage

OLD = Path("/opt/remnashop")
CADDY = Path("/opt/caddy/Caddyfile")
RUN = Path("/opt/remnashop-cutover")
ORIGINAL = "remnashop-121"
RETRY = "remnashop-121-r1"
PROJECT = ORIGINAL
PRIVATE = {"rs121-db", "rs121-cache", "migrate", "device-init", "api"}
LIVE = {"telegram", "tobevpn", "gateway", "scheduler", "worker"}
SAFE = {"freezing", "capturing", "installing", "private", "ready", "returning"}
OLD_ROUTE = (
    "bot2.zchk.ru, bot2.tobevpn.help { encode zstd gzip reverse_proxy remnashop:5000 }"
)


# Use the release's own interactive CLI and validator. Only retry input
# errors that precede the database transaction. Never print validation input.
OWNER_CLI = """
import asyncio
import sys
import termios
from pydantic import ValidationError
from app.cli.claim_imported_owner import main, ClaimDeniedError

async def run():
    while True:
        if sys.stdin.isatty():
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        try:
            await main()
            return
        except ValidationError as error:
            if error.title != "BootstrapRequest":
                raise
            fields = {e["loc"] for e in error.errors(include_input=False)}
            if not fields or not fields <= {("login",), ("password",)}:
                raise
            if ("login",) in fields:
                print("Invalid login. Use 3-64 Latin letters, digits, dot, underscore or hyphen.")
            if ("password",) in fields:
                print("Invalid password. Use 24+ characters including A-Z, a-z and a digit.")
        except ClaimDeniedError as error:
            if str(error) != "Passwords differ.":
                raise
            print("Passwords differ. Please enter the credentials again.")

try:
    asyncio.run(run())
except ClaimDeniedError as error:
    sys.exit(str(error))
except Exception as error:
    sys.exit("Owner registration failed (" + type(error).__name__ + ").")
"""


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def release_tag(tag):
    # The first pre-release predates the owner command and panel failover.
    require(
        re.fullmatch(r"v1\.2\.1-zchk[1-9][0-9]*", tag or ""),
        "Specify --release with the published 1.2.1 fork build containing the migration changes",
    )
    return tag


def check_business_data(rows, expected):
    tracked = {
        "table public." + name
        for name in (
            "transactions",
            "subscriptions",
            "referrals",
            "referral_rewards",
            "user_sessions",
            "api_tokens",
            "recurring_payments",
        )
    } | {"table tobevpn.device_sessions"}
    actual = {}
    for line in rows.decode().splitlines():
        kind, name, value = line.split("|", 2)
        actual[kind + " " + name] = value
    require(
        all(key in expected and actual.get(key) == expected[key] for key in tracked),
        "Business data changed in the private stack. Reconcile before continuing",
    )


def docker(*args, data=b""):
    return lab.docker(*args, data=data, timeout=600).decode().strip()


def cache_cli(container, *args):
    return docker(
        "exec",
        container,
        "sh",
        "-ec",
        'if [ -n "${REDIS_PASSWORD:-}" ]; then export VALKEYCLI_AUTH="$REDIS_PASSWORD"; fi; '
        'exec valkey-cli "$@"',
        "cache",
        *args,
    )


def memory_only(container):
    config = json.loads(
        cache_cli(
            container,
            "--json",
            "CONFIG",
            "GET",
            "dir",
            "dbfilename",
            "save",
            "appendonly",
        )
    )
    require(
        isinstance(config, dict)
        and config.get("dir") == "/data"
        and config.get("appendonly") in ("yes", "no")
        and isinstance(config.get("save"), str),
        "Cannot verify Valkey persistence",
    )
    if config["appendonly"] == "yes" or config["save"]:
        return False
    require(config.get("dbfilename") == "dump.rdb", "Unexpected Valkey RDB name")
    docker(
        "exec",
        container,
        "sh",
        "-ec",
        "command -v valkey-check-rdb >/dev/null && command -v sha256sum >/dev/null && "
        "test -w /data && test ! -e /data/dump.rdb && test ! -L /data/dump.rdb",
    )
    return True


def retire_snapshot(container, digest):
    # Once loaded, a one-off RDB must never replay stale tasks on a later restart.
    require(re.fullmatch("[0-9a-f]{64}", digest), "Invalid Valkey snapshot hash")
    docker(
        "exec",
        container,
        "sh",
        "-ec",
        """
        if [ -n "${REDIS_PASSWORD:-}" ]; then export VALKEYCLI_AUTH="$REDIS_PASSWORD"; fi
        n=0
        until [ "$(valkey-cli --raw PING)" = PONG ]; do
            n=$((n+1))
            test "$n" -lt 90 || exit 1
            sleep 1
        done
        cd /data
        saved=".cutover-$1.rdb"
        if [ -e dump.rdb ]; then
            test ! -L dump.rdb && test ! -e "$saved" && test ! -L "$saved" || exit 1
            echo "$1  dump.rdb" | sha256sum -c - >/dev/null
            mv dump.rdb "$saved"
        fi
        echo "$1  $saved" | sha256sum -c - >/dev/null
    """,
        "cache",
        digest,
    )


def check_empty_capture(folder):
    expected = {"target.env", "0075.state", "0075.dump", "source.tar.gz", "valkey.tar"}
    require(
        folder.is_dir()
        and not folder.is_symlink()
        and {p.name for p in folder.iterdir()} == expected
        and all(
            not p.is_symlink() and p.is_file() and p.stat().st_size
            for p in folder.iterdir()
        ),
        "Unexpected recovery files. Review before retry",
    )
    with tarfile.open(folder / "valkey.tar", "r:") as archive:
        require(
            all(m.isdir() for m in archive),
            "Cache archive contains files. Review before retry",
        )


def save(path, contents):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as file:
        file.write(contents)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inventory(project=None):
    ids = docker(
        "ps",
        "-aq",
        "--filter",
        "label=com.docker.compose.project=" + (project or PROJECT),
    ).split()
    if not ids:
        return {}
    result = {}
    for info in json.loads(docker("inspect", *ids)):
        name = info["Config"]["Labels"]["com.docker.compose.service"]
        require(name not in result, "Duplicate target container")
        result[name] = info
    return result


def check_stopped_private(previous):
    current = inventory(ORIGINAL)
    require(set(current) == PRIVATE, "Expected only the previous private services")
    for name, info in current.items():
        require(
            info["State"]["Status"] == "exited"
            and info["Image"] == previous["images"][name]
            and not info["HostConfig"]["PortBindings"]
            and set(info["NetworkSettings"]["Networks"]) <= {ORIGINAL + "_private"},
            "Previous private service changed or running: " + name,
        )
    require(
        docker("network", "inspect", "--format", "{{.Internal}}", ORIGINAL + "_private")
        == "true",
        "Previous project is not private",
    )


def select_project():
    archive = RUN / "returned-owner"
    require(
        not archive.is_symlink() and not (RUN / "archiving-owner").exists(),
        "Incomplete owner archive. Check recovery directory",
    )
    if not archive.exists():
        return ORIGINAL
    previous = json.loads((archive / "state.json").read_bytes())
    require(
        previous.get("phase") == "returned"
        and "baseline" not in previous
        and previous.get("manifest") == kit.sha(archive / "backup/manifest.json"),
        "Previous archive mismatch",
    )
    return RETRY


def caddy_check(content):
    docker(
        "exec",
        "-i",
        "caddy",
        "caddy",
        "validate",
        "--config",
        "-",
        "--adapter",
        "caddyfile",
        data=content,
    )


def check_route():
    require(
        not CADDY.is_symlink() and " ".join(CADDY.read_text().split()) == OLD_ROUTE,
        "Unexpected old Caddyfile. Review routes before migration",
    )
    info = json.loads(docker("inspect", "caddy"))[0]
    require(
        "remnawave-network" in info["NetworkSettings"]["Networks"]
        and any(
            m["Source"] == str(CADDY) and m["Destination"] == "/etc/caddy/Caddyfile"
            for m in info["Mounts"]
        ),
        "Check Caddy network and bind mount",
    )
    require(
        docker("exec", "caddy", "cat", "/etc/caddy/Caddyfile")
        == CADDY.read_text().strip(),
        "Caddy sees a different file",
    )
    caddy_check((ROOT / "deploy/Caddyfile.zchk").read_bytes())


class Window:
    def __init__(self, variant):
        self.variant = variant
        self.journal = RUN / "state.json"
        self.bundle = RUN / "backup"
        self.data = {"variant": variant, "project": PROJECT}

    def mark(self, phase):
        self.data["phase"] = phase
        save(self.journal, json.dumps(self.data, sort_keys=True).encode())
        print("Phase:", phase, flush=True)

    def compose(self, private=False, pinned=False):
        args = [
            "compose",
            "--project-directory",
            str(ROOT),
            "-p",
            PROJECT,
            "--env-file",
            str(ROOT / ".env"),
            "-f",
            str(ROOT / f"docker-compose.prod.{self.variant}.yml"),
            "-f",
            str(ROOT / "docker-compose.caddy.yml"),
        ]
        if pinned:
            args.extend(["-f", str(self.bundle / "1069.json")])
        if private:
            args.extend(["-f", str(ROOT / "deploy/private.yml")])
        return args

    def preflight(self, pull):
        require(not self.journal.exists(), "Existing window. Check status first")
        if PROJECT == RETRY:
            check_stopped_private(
                json.loads((RUN / "returned-owner/state.json").read_bytes())
            )
            print("Previous private services stopped. Fresh project:", PROJECT)
        require(
            not inventory()
            and not docker(
                "volume",
                "ls",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + PROJECT,
            ),
            "Existing target project or volumes. Do not reuse a previous installation",
        )
        check_route()
        old = check_legacy.check()
        require(
            old[kit.DB][1] == kit.PROD_DB and old[kit.CACHE][1] == kit.PROD_CACHE,
            "Unexpected infrastructure images",
        )
        if memory_only(old[kit.CACHE][0]):
            print("Memory-only Valkey. Upgrade will take a one-time RDB snapshot.")
        lab.require_schema(old[kit.DB][0], "0075", 37)
        require(
            not self.bundle.exists(),
            "Existing recovery folder. Review previous window first",
        )
        require((OLD / "assets").is_dir(), "Legacy assets missing")
        print(migrate_env.prepare(OLD / ".env"))
        config = json.loads(docker(*self.compose(), "config", "--format", "json"))
        private = json.loads(
            docker(*self.compose(private=True), "config", "--format", "json")
        )
        require(
            private["networks"]["private"]["internal"]
            and all(
                set(private["services"][name]["networks"]) == {"private"}
                and not private["services"][name].get("ports")
                for name in PRIVATE
            ),
            "Private bootstrap is not isolated",
        )
        require(
            config["networks"]["caddy"]["name"] == "remnawave-network"
            and "remnashop-121-gateway"
            in config["services"]["gateway"]["networks"]["caddy"]["aliases"],
            "Unexpected Caddy network",
        )
        names = set(docker("volume", "ls", "-q").splitlines())
        require(
            all(v["name"] not in names for v in config["volumes"].values()),
            "Existing volume with target name",
        )
        require(
            config["services"]["api"]["environment"]["APP_DOMAIN"]
            in {"bot2.zchk.ru", "bot2.tobevpn.help"},
            "APP_DOMAIN differs from Caddy routes",
        )
        if pull:
            docker(*self.compose(), "pull", "api", "tobevpn", "telegram", "gateway")
        images = {s: kit.image_id(v["image"]) for s, v in config["services"].items()}
        require(
            images["rs121-db"] == kit.PROD_DB
            and images["rs121-cache"] == kit.PROD_CACHE,
            "Infrastructure tags changed",
        )
        for name in ("api", "telegram"):
            try:
                docker(
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--entrypoint",
                    "python",
                    images[name],
                    "-c",
                    "from pathlib import Path; assert Path('app/core/panel_failover.py').is_file() and Path('app/cli/claim_imported_owner.py').is_file()",
                )
            except RuntimeError:
                raise RuntimeError(
                    "Release lacks 5.3.5.3. Publish and pin updated images before stopping 0075"
                ) from None
        self.data.update(
            old=old,
            images=images,
            source_env=kit.sha(OLD / ".env"),
            target_env=kit.sha(ROOT / ".env"),
        )
        print("Preflight passed. Legacy services still running.")

    def up(self, *names, private=False):
        docker(
            *self.compose(private=private, pinned=True),
            "up",
            "-d",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "180",
            *names,
        )

    def frozen(self):
        require(
            {k: list(v) for k, v in kit.cold().items()}
            == {k: list(v) for k, v in self.data["old"].items()},
            "Legacy containers changed",
        )
        require(
            kit.sha(OLD / ".env") == self.data["source_env"]
            and kit.sha(ROOT / ".env") == self.data["target_env"],
            "Environment changed",
        )
        if "manifest" in self.data:
            for name in (
                f"docker-compose.prod.{self.variant}.yml",
                "docker-compose.caddy.yml",
                "deploy/shop.conf",
                "deploy/private.yml",
            ):
                require(
                    kit.sha(ROOT / name) == kit.sha(self.bundle / name),
                    "Stack configuration changed",
                )
            require(
                kit.sha(self.bundle / "manifest.json") == self.data["manifest"]
                and kit.verify(self.bundle) == "frozen",
                "Recovery bundle changed",
            )
            require(
                kit.fingerprint(kit.state(self.data["old"][kit.DB][0]))
                == json.loads((self.bundle / "0075.state").read_bytes()),
                "Legacy database changed",
            )

    def archive_freeze(self, *, empty_cache=False):
        previous = json.loads(self.journal.read_bytes())
        require(
            previous.get("phase") == "returned"
            and not any(k in previous for k in ("manifest", "baseline", "cache_rdb")),
            "Retry requires a returned window before capture completed",
        )
        if empty_cache:
            require(
                previous.get("pending") == 0, "Review pending transactions before retry"
            )
            check_empty_capture(self.bundle)
        else:
            require(
                "pending" not in previous
                and not self.bundle.exists()
                and not self.bundle.is_symlink(),
                "Retry requires a returned window before capture without a backup",
            )
        require(
            not inventory()
            and not docker(
                "volume",
                "ls",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + PROJECT,
            ),
            "Target already exists. Review before retry",
        )
        self.check_returned(previous)
        if empty_cache:
            require(
                memory_only(previous["old"][kit.CACHE][0]),
                "Persistent cache detected. Review before retry",
            )
        import tempfile

        archive = Path(tempfile.mkdtemp(prefix="returned-", dir=RUN))
        for name in ("Caddyfile.old", "Caddyfile.new"):
            save(archive / name, (RUN / name).read_bytes())
        if empty_cache:
            self.bundle.rename(archive / "backup")
        self.journal.rename(archive / "state.json")
        print("Previous freeze archived in", archive, "No containers stopped.")

    def check_returned(self, previous):
        check_route()
        require(
            CADDY.read_bytes() == (RUN / "Caddyfile.old").read_bytes(),
            "Caddyfile changed",
        )
        old = check_legacy.check()
        require(
            {name: list(info) for name, info in old.items()} == previous["old"],
            "Legacy containers changed",
        )
        require(
            kit.sha(OLD / ".env") == previous["source_env"]
            and kit.sha(ROOT / ".env") == previous["target_env"],
            "Environment changed",
        )

    def archive_owner(self):
        previous = json.loads(self.journal.read_bytes())
        archive = RUN / "returned-owner"
        require(
            PROJECT == ORIGINAL
            and not archive.exists()
            and not archive.is_symlink()
            and previous.get("phase") == "returned"
            and previous.get("variant") == self.variant == "external"
            and "baseline" not in previous
            and previous.get("manifest")
            and not self.bundle.is_symlink()
            and kit.sha(self.bundle / "manifest.json") == previous["manifest"]
            and kit.verify(self.bundle) == "frozen",
            "Expected a returned private window with a verified frozen backup",
        )
        self.check_returned(previous)
        check_stopped_private(previous)
        require(
            not inventory(RETRY)
            and not docker(
                "volume",
                "ls",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + RETRY,
            ),
            "Retry project already exists",
        )
        cache = previous["old"][kit.CACHE][0]
        require(
            "cache_rdb" in previous and memory_only(cache),
            "Check previous cache restore",
        )
        # No Docker changes. The original project and all its volumes stay stopped.
        # Publish the retry marker only once the archive is complete.
        staging = RUN / "archiving-owner"
        staging.mkdir(mode=0o700)
        for name in ("Caddyfile.old", "Caddyfile.new"):
            save(staging / name, (RUN / name).read_bytes())
        self.bundle.rename(staging / "backup")
        self.journal.rename(staging / "state.json")
        staging.rename(archive)
        print("Private attempt archived in", archive, "No containers changed.")
        print("Next upgrade uses a fresh database and volumes in", RETRY)

    def install(self):
        if PROJECT == ORIGINAL:
            kit.install(self.bundle)
            return
        # The pinned release's kit.install only knows the original project.
        current = inventory()
        require(
            PROJECT == RETRY and set(current) == {"rs121-db"},
            "Expected only retry database",
        )
        db = current["rs121-db"]
        require(
            db["State"]["Running"]
            and db["Image"] == kit.PROD_DB
            and set(db["NetworkSettings"]["Networks"]) == {RETRY + "_private"}
            and not db["HostConfig"]["PortBindings"]
            and any(
                m["Type"] == "volume"
                and m["Name"] == RETRY + "_db"
                and m["Destination"] == "/var/lib/postgresql/data"
                for m in db["Mounts"]
            ),
            "Unexpected retry database",
        )
        expected = {
            k.encode(): v.encode()
            for k, v in json.loads((self.bundle / "1069.state").read_bytes()).items()
        }
        stage.install_empty(
            db["Id"], (self.bundle / "1069.dump").read_bytes(), expected
        )

    def stop_legacy(self, name):
        container = self.data["old"][name][0]
        # Taskiq scheduler uses asyncio.run. Its PID 1 handles SIGINT for cancellation.
        scheduler = name == "remnashop-taskiq-scheduler"
        signal = ("--signal", "SIGINT") if scheduler else ()
        docker("stop", *signal, "-t", "90", container)
        status, code, oom = docker(
            "inspect",
            "--format",
            "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}",
            container,
        ).split()
        print(f"{name}: {status}, exit={code}, OOMKilled={oom}", flush=True)
        allowed = ("0",) if scheduler else ("0", "143")
        require(
            status == "exited" and code in allowed and oom == "false",
            f"Unclean shutdown of {name} (exit={code}, OOMKilled={oom})",
        )

    def snapshot_cache(self):
        cache = self.data["old"][kit.CACHE][0]
        if not memory_only(cache):
            return
        require(cache_cli(cache, "--raw", "SAVE") == "OK", "Valkey SAVE failed")
        digest = docker("exec", cache, "sha256sum", "/data/dump.rdb").split()[0]
        require(re.fullmatch("[0-9a-f]{64}", digest), "Missing Valkey snapshot hash")
        self.data["cache_rdb"] = digest
        self.mark("freezing")
        docker("exec", cache, "valkey-check-rdb", "/data/dump.rdb")
        print("One-time Valkey snapshot verified.", flush=True)

    def verify_cache(self):
        if "cache_rdb" not in self.data:
            return
        with tarfile.open(self.bundle / "valkey.tar", "r:") as archive:
            snapshots = [
                m for m in archive if m.isfile() and Path(m.name).parts == ("dump.rdb",)
            ]
            require(len(snapshots) == 1, "Missing or ambiguous Valkey snapshot")
            with archive.extractfile(snapshots[0]) as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    == self.data["cache_rdb"],
                    "Valkey snapshot changed during capture",
                )

    def isolate(self):
        old = self.data["old"]
        self.mark("freezing")
        for name in (
            "remnashop-taskiq-scheduler",
            "remnashop",
            "remnashop-taskiq-worker",
        ):
            self.stop_legacy(name)
        self.snapshot_cache()
        self.stop_legacy(kit.CACHE)
        self.frozen()
        self.mark("capturing")
        pending = lab.sql(
            old[kit.DB][0],
            b"SELECT count(*) FROM transactions WHERE status::text='PENDING'",
        ).strip()
        self.data["pending"] = int(pending)
        print("Pending transactions:", int(pending))
        self.bundle.mkdir(mode=0o700)
        kit.capture(self.bundle, self.variant, with_settings=True)
        self.verify_cache()
        self.data["manifest"] = kit.sha(self.bundle / "manifest.json")
        planned = json.loads((self.bundle / "images.json").read_bytes())["1069"]
        require(
            all(planned[k] == v for k, v in self.data["images"].items()),
            "Target images changed",
        )
        self.frozen()
        self.mark("installing")
        self.up("rs121-db", private=True)
        self.install()
        self.mark("private")
        self.up("api", private=True)
        self.check_private()
        subprocess.run(
            [
                "docker",
                *self.compose(private=True, pinned=True),
                "exec",
                "api",
                "python",
                "-c",
                OWNER_CLI,
            ],
            check=True,
        )
        self.check_private()
        self.data["baseline"] = self.snapshot()
        self.mark("ready")

    def check_private(self):
        current = inventory()
        require(set(current) == PRIVATE, "Unexpected services during isolated startup")
        for name, info in current.items():
            require(info["Image"] == self.data["images"][name], "Image mismatch")
            if name in ("migrate", "device-init"):
                require(
                    info["State"]["Status"] == "exited"
                    and info["State"]["ExitCode"] == 0,
                    "Initialization failed",
                )
            else:
                require(
                    info["State"]["Health"]["Status"] == "healthy"
                    and set(info["NetworkSettings"]["Networks"])
                    == {PROJECT + "_private"},
                    "Expected healthy isolated service",
                )
        require(
            docker(
                "network", "inspect", "--format", "{{.Internal}}", PROJECT + "_private"
            )
            == "true",
            "Unexpected network",
        )

    def snapshot(self):
        db = inventory()["rs121-db"]["Id"]
        rows = stage.target_sql(db, lab.sql_file("fingerprint.sql"))

        check_business_data(rows, json.loads((self.bundle / "1069.state").read_bytes()))
        return hashlib.sha256(rows).hexdigest()

    def rollback(self):
        require(
            self.data["phase"] in SAFE,
            "Automatic rollback blocked. Reconcile 1069 writes first",
        )
        require(
            CADDY.read_bytes() == (RUN / "Caddyfile.old").read_bytes(), "Proxy changed"
        )
        current = inventory()
        require(
            set(current) <= PRIVATE, "Unexpected live services. Manual review required"
        )
        for name, info in current.items():
            require(
                info["Image"] == self.data["images"][name]
                and set(info["NetworkSettings"]["Networks"]) <= {PROJECT + "_private"}
                and not info["HostConfig"]["PortBindings"],
                "Target was not isolated",
            )
        if self.data["phase"] == "private":
            self.snapshot()
        if "baseline" in self.data and self.data["phase"] != "returning":
            require(
                self.snapshot() == self.data["baseline"],
                "1069 changed after owner setup. Review before rollback",
            )
        self.mark("returning")
        for name in ("api", "device-init", "migrate", "rs121-cache", "rs121-db"):
            if name in current:
                docker("stop", "-t", "60", current[name]["Id"])
        require(
            not any(c["State"]["Running"] for c in inventory().values()),
            "Target still running",
        )
        for name in (kit.CACHE, *check_legacy.APPS):
            container = self.data["old"][name][0]
            docker("start", container)
            if name == kit.CACHE and "cache_rdb" in self.data:
                retire_snapshot(container, self.data["cache_rdb"])
        check_legacy.check()
        self.mark("returned")
        print("0075 started. Retain the recovery directory and isolated volumes.")

    def activate(self):
        self.frozen()
        self.check_private()
        check_route()
        require(
            self.snapshot() == self.data["baseline"], "1069 changed before activation"
        )
        # From here even a failed command could have delivered external events.
        self.mark("activating")
        self.finish()

    def finish(self):
        require(
            self.data["phase"] in ("activating", "routing"), "No interrupted activation"
        )
        self.frozen()
        require(
            (RUN / "Caddyfile.new").read_bytes()
            == (self.bundle / "deploy/Caddyfile.zchk").read_bytes(),
            "Saved Caddy route differs from the verified bundle",
        )
        require(
            CADDY.read_bytes()
            in (
                (RUN / "Caddyfile.old").read_bytes(),
                (RUN / "Caddyfile.new").read_bytes(),
            ),
            "Caddyfile modified outside the window",
        )
        if self.data["phase"] == "activating":
            self.up("gateway", "worker", "scheduler")
        current = inventory()
        for name in (PRIVATE | LIVE) - {"migrate", "device-init"}:
            info = current[name]
            require(
                info["Image"] == self.data["images"][name]
                and info["State"]["Running"]
                and info["State"].get("Health", {}).get("Status", "healthy")
                == "healthy",
                "Check target service " + name,
            )
        docker(
            "exec", "caddy", "wget", "-qO-", "http://remnashop-121-gateway:8080/readyz"
        )
        route = (RUN / "Caddyfile.new").read_bytes()
        caddy_check(route)
        self.mark("routing")
        # Caddy uses a single-file bind mount. Keep the inode.
        with CADDY.open("wb") as file:
            file.write(route)
            file.flush()
            os.fsync(file.fileno())
        require(
            docker("exec", "caddy", "cat", "/etc/caddy/Caddyfile")
            == route.decode().strip(),
            "Caddy bind mount differs",
        )
        docker(
            "exec",
            "caddy",
            "caddy",
            "reload",
            "--config",
            "/etc/caddy/Caddyfile",
            "--adapter",
            "caddyfile",
        )
        self.mark("live")

    def upgrade(self, pull):
        require(
            sys.stdin.isatty(), "Interactive terminal required for owner credentials"
        )
        self.preflight(pull)
        save(RUN / "Caddyfile.old", CADDY.read_bytes())
        save(RUN / "Caddyfile.new", (ROOT / "deploy/Caddyfile.zchk").read_bytes())
        try:
            self.isolate()
            self.activate()
        except BaseException:
            if self.data.get("phase") in SAFE:
                print(
                    "Closed phase failed. Checking whether 0075 can restart.",
                    file=sys.stderr,
                )
                self.rollback()
            else:
                print(
                    "External writes possible. Do not start 0075. Check status and use finish.",
                    file=sys.stderr,
                )
            raise


def main():
    global PROJECT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "preflight",
            "upgrade",
            "status",
            "rollback",
            "finish",
            "archive-freeze",
            "archive-cache",
            "archive-owner",
        ),
    )
    parser.add_argument(
        "--variant", choices=("internal", "external"), default="external"
    )
    parser.add_argument(
        "--pull",
        action="store_true",
        help="Fetch target application and gateway images before downtime",
    )
    parser.add_argument(
        "--release", help="Published fork version for preflight/upgrade"
    )
    args = parser.parse_args()
    require(sys.platform == "linux" and os.geteuid() == 0, "Run on Linux as root")
    import fcntl

    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    for k in list(os.environ):
        if k not in (
            "PATH",
            "HOME",
            "DOCKER_CONFIG",
            "XDG_RUNTIME_DIR",
            "TERM",
            "LANG",
        ):
            del os.environ[k]
    os.chdir(OLD)
    require(
        not RUN.is_symlink() and not RUN.resolve().is_relative_to(ROOT.resolve()),
        "Use a separate recovery directory",
    )
    RUN.mkdir(mode=0o700, exist_ok=True)
    require(
        RUN.stat().st_uid == 0 and not RUN.stat().st_mode & 0o077,
        "Expected root-only recovery directory",
    )
    with (RUN / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        PROJECT = select_project()
        window = Window(args.variant)
        if args.action in ("preflight", "upgrade"):
            tag = args.release
            if not tag and (ROOT / ".env").is_file():
                tag = migrate_env.read_fields(ROOT / ".env", ("FORK_RELEASE",))[
                    "FORK_RELEASE"
                ]
            migrate_env.RELEASE = release_tag(tag or migrate_env.RELEASE)
        if args.action == "archive-owner":
            window.archive_owner()
        elif args.action in ("archive-freeze", "archive-cache"):
            window.archive_freeze(empty_cache=args.action == "archive-cache")
        elif args.action == "preflight":
            window.preflight(args.pull)
        elif args.action == "upgrade":
            window.upgrade(args.pull)
        else:
            if args.action == "status" and not window.journal.exists():
                print("No recorded maintenance window.")
                return
            window.data = json.loads(window.journal.read_bytes())
            require(
                window.data.get("project", ORIGINAL) == PROJECT,
                "Window project mismatch",
            )
            window.variant = window.data["variant"]
            if args.action == "status":
                for key in ("phase", "project", "variant", "pending", "manifest"):
                    print(key, window.data.get(key, "-"))
                for name, info in inventory().items():
                    print(name, info["State"]["Status"])
            elif args.action == "rollback":
                window.rollback()
            else:
                window.finish()


if __name__ == "__main__":
    try:
        main()
    except (
        RuntimeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
        tarfile.TarError,
        KeyError,
    ) as error:
        sys.exit(
            str(error)
            if isinstance(error, RuntimeError)
            else f"Stopped ({type(error).__name__}). Check status using this same cutover script."
        )

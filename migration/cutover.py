"""One maintenance window on the zchk Docker host. Never delete or overwrite a database."""

import argparse
import re
import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import recovery as kit
from recovery import ROOT, check_legacy, lab, migrate_env, stage

OLD = Path("/opt/remnashop")
CADDY = Path("/opt/caddy/Caddyfile")
RUN = Path("/opt/remnashop-cutover")
PROJECT = "remnashop-121"
PRIVATE = {"rs121-db", "rs121-cache", "migrate", "device-init", "api"}
LIVE = {"telegram", "tobevpn", "gateway", "scheduler", "worker"}
SAFE = {"freezing", "capturing", "installing", "private", "ready", "returning"}
OLD_ROUTE = (
    "bot2.zchk.ru, bot2.tobevpn.help { encode zstd gzip reverse_proxy remnashop:5000 }"
)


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


def inventory():
    ids = docker(
        "ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT
    ).split()
    if not ids:
        return {}
    result = {}
    for info in json.loads(docker("inspect", *ids)):
        name = info["Config"]["Labels"]["com.docker.compose.service"]
        require(name not in result, "Duplicate target container")
        result[name] = info
    return result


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
        self.data = {"variant": variant}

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

    def archive_freeze(self):
        # Only a returned attempt before capture. Keep the lock in place.
        previous = json.loads(self.journal.read_bytes())
        require(
            previous.get("phase") == "returned"
            and not any(k in previous for k in ("pending", "manifest", "baseline"))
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
        import tempfile

        archive = Path(tempfile.mkdtemp(prefix="returned-", dir=RUN))
        for name in ("Caddyfile.old", "Caddyfile.new"):
            save(archive / name, (RUN / name).read_bytes())
        self.journal.rename(archive / "state.json")
        print("Previous freeze archived in", archive, "No containers stopped.")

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

    def isolate(self):
        old = self.data["old"]
        self.mark("freezing")
        for name in (
            "remnashop-taskiq-scheduler",
            "remnashop",
            "remnashop-taskiq-worker",
            kit.CACHE,
        ):
            self.stop_legacy(name)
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
        self.data["manifest"] = kit.sha(self.bundle / "manifest.json")
        planned = json.loads((self.bundle / "images.json").read_bytes())["1069"]
        require(
            all(planned[k] == v for k, v in self.data["images"].items()),
            "Target images changed",
        )
        self.frozen()
        self.mark("installing")
        self.up("rs121-db", private=True)
        kit.install(self.bundle)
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
                "-m",
                "app.cli.claim_imported_owner",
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
            docker("start", self.data["old"][name][0])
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
        window = Window(args.variant)
        if args.action in ("preflight", "upgrade"):
            tag = args.release
            if not tag and (ROOT / ".env").is_file():
                tag = migrate_env.read_fields(ROOT / ".env", ("FORK_RELEASE",))[
                    "FORK_RELEASE"
                ]
            migrate_env.RELEASE = release_tag(tag or migrate_env.RELEASE)
        if args.action == "archive-freeze":
            window.archive_freeze()
        elif args.action == "preflight":
            window.preflight(args.pull)
        elif args.action == "upgrade":
            window.upgrade(args.pull)
        else:
            if args.action == "status" and not window.journal.exists():
                print("No recorded maintenance window.")
                return
            window.data = json.loads(window.journal.read_bytes())
            window.variant = window.data["variant"]
            if args.action == "status":
                for key in ("phase", "variant", "pending", "manifest"):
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
        KeyError,
    ) as error:
        sys.exit(
            str(error)
            if isinstance(error, RuntimeError)
            else f"Stopped ({type(error).__name__}). Check bash migrate.sh status."
        )

"""Fault injection for the 0075 -> 1069 maintenance window. No Docker required."""

import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, call

import cutover as c


class WindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for key, value in dict(ROOT=root, RUN=root, CADDY=root / "Caddyfile").items():
            self.enterContext(patch.object(c, key, value))
        (root / "deploy").mkdir()
        (root / "deploy/Caddyfile.zchk").write_bytes(b"new")
        c.CADDY.write_bytes(b"old")
        (root / "Caddyfile.old").write_bytes(b"old")
        (root / "Caddyfile.new").write_bytes(b"new")
        self.enterContext(patch.object(c.sys.stdin, "isatty", return_value=True))
        self.enterContext(
            patch.object(
                c, "save", side_effect=lambda path, content: path.write_bytes(content)
            )
        )
        self.enterContext(patch.object(c.check_legacy, "check"))
        self.docker = self.enterContext(patch.object(c, "docker"))
        self.current = self.enterContext(patch.object(c, "inventory", return_value={}))
        (root / "backup/deploy").mkdir(parents=True)
        (root / "backup/deploy/Caddyfile.zchk").write_bytes(b"new")
        self.window = c.Window("external")
        self.window.data.update(
            old={
                name: [name, "img"]
                for name in (*c.check_legacy.APPS, c.kit.CACHE, c.kit.DB)
            },
            images={name: "img" for name in c.PRIVATE | c.LIVE},
        )
        self.pre = self.enterContext(patch.object(self.window, "preflight"))

    def test_reject_stale_or_floating_release(self):
        for tag in ("v1.2.1-zchk0", "latest", "v1.2.1-zchk1-telegram"):
            with self.assertRaises(RuntimeError):
                c.release_tag(tag)
        self.assertEqual(c.release_tag("v1.2.1-zchk1"), "v1.2.1-zchk1")

    def test_business_fingerprint_after_owner_registration(self):
        names = [
            "public." + n
            for n in (
                "subscriptions",
                "transactions",
                "referrals",
                "referral_rewards",
                "user_sessions",
                "api_tokens",
                "recurring_payments",
            )
        ]
        names += ["tobevpn.device_sessions"]
        expected = {"table " + k: "1|original" for k in names}
        expected["table public.users"] = "1|unclaimed"
        data = (
            "".join("table|" + k + "|1|original\n" for k in names).encode()
            + b"table|public.users|1|claimed\n"
        )
        c.check_business_data(data, expected)
        for k in names:
            with self.assertRaises(RuntimeError):
                c.check_business_data(data, {**expected, "table " + k: "2|changed"})

    def test_only_scheduler_uses_interrupt(self):
        for name in (*c.check_legacy.APPS, c.kit.CACHE):
            with self.subTest(service=name):
                self.docker.reset_mock()
                self.docker.side_effect = ["", "exited 0 false"]
                self.window.stop_legacy(name)
                opts = (
                    ("--signal", "SIGINT")
                    if name == "remnashop-taskiq-scheduler"
                    else ()
                )
                self.assertEqual(
                    self.docker.call_args_list[0], call("stop", *opts, "-t", "90", name)
                )

    def test_unclean_stop_still_rejected(self):
        for result in (
            "exited 137 false",
            "exited 0 true",
            "running 0 false",
            "exited 130 false",
            "exited 1 false",
        ):
            with (
                self.subTest(result=result),
                self.assertRaisesRegex(RuntimeError, "Unclean shutdown"),
            ):
                self.docker.side_effect = ["", result]
                self.window.stop_legacy("remnashop-taskiq-scheduler")

    def test_archive_only_returned_freeze(self):
        self.window.bundle = c.RUN / "absent"
        self.window.data.update(source_env="hash", target_env="hash")
        self.docker.return_value = ""
        self.window.mark("activating")
        with self.assertRaisesRegex(RuntimeError, "before capture"):
            self.window.archive_freeze()
        self.window.mark("returned")
        original = self.window.journal.read_bytes()
        with (
            patch.object(c, "check_route"),
            patch.object(c.kit, "sha", return_value="hash"),
            patch.object(c.check_legacy, "check", return_value=self.window.data["old"]),
        ):
            self.window.archive_freeze()
        self.assertFalse(self.window.journal.exists())
        self.assertEqual(
            next(c.RUN.glob("returned-*/state.json")).read_bytes(), original
        )

    def test_never_archive_existing_bundle(self):
        self.window.mark("returned")
        with self.assertRaisesRegex(RuntimeError, "before capture"):
            self.window.archive_freeze()
        self.assertTrue(self.window.journal.exists())

    def test_returned_empty_cache_archived_intact(self):
        folder = c.RUN / "partial"
        self.window.bundle = folder
        folder.mkdir()
        for name in ("target.env", "0075.state", "0075.dump", "source.tar.gz"):
            (folder / name).write_bytes(b"partial")
        with tarfile.open(folder / "valkey.tar", "w"):
            pass
        self.window.data.update(source_env="hash", target_env="hash", pending=0)
        self.window.mark("returned")
        self.docker.return_value = ""
        with (
            patch.object(c, "check_route"),
            patch.object(c.kit, "sha", return_value="hash"),
            patch.object(c.check_legacy, "check", return_value=self.window.data["old"]),
            patch.object(c, "memory_only", return_value=True) as memory,
        ):
            with self.assertRaises(RuntimeError):
                self.window.archive_freeze()
            with tarfile.open(folder / "valkey.tar", "w") as archive:
                archive.add(folder / "0075.dump", arcname="dump.rdb")
            with self.assertRaisesRegex(RuntimeError, "contains files"):
                self.window.archive_freeze(empty_cache=True)
            with tarfile.open(folder / "valkey.tar", "w"):
                pass
            (folder / "manifest.json").touch()
            with self.assertRaisesRegex(RuntimeError, "Unexpected recovery"):
                self.window.archive_freeze(empty_cache=True)
            (folder / "manifest.json").unlink()
            memory.return_value = False
            with self.assertRaisesRegex(RuntimeError, "Persistent cache"):
                self.window.archive_freeze(empty_cache=True)
            memory.return_value = True
            self.window.archive_freeze(empty_cache=True)
        self.assertFalse(self.window.journal.exists())
        self.assertFalse(folder.exists())
        archive = next(c.RUN.glob("returned-*"))
        self.assertTrue((archive / "state.json").exists())
        self.assertEqual((archive / "backup/0075.dump").read_bytes(), b"partial")

    def test_persistent_modes_do_not_force_save(self):
        for append, save in (("yes", ""), ("no", "3600 1")):
            with patch.object(
                c,
                "cache_cli",
                return_value=json.dumps(
                    dict(dir="/data", appendonly=append, save=save)
                ),
            ) as cli:
                self.window.snapshot_cache()
                cli.assert_called_once()
                self.docker.assert_not_called()
                self.assertNotIn("cache_rdb", self.window.data)

    def test_failed_save_returns_before_cache_stop(self):
        with (
            patch.object(self.window, "stop_legacy") as stop,
            patch.object(c, "memory_only", return_value=True),
            patch.object(c, "cache_cli", return_value="ERR"),
            self.assertRaisesRegex(RuntimeError, "SAVE failed"),
        ):
            self.window.upgrade(False)
        self.assertNotIn(call(c.kit.CACHE), stop.call_args_list)
        self.assertEqual(self.window.data["phase"], "returned")

    def test_changed_rdb_refused(self):
        path = self.window.bundle / "valkey.tar"
        with tarfile.open(path, "w") as archive:
            archive.add(c.CADDY, arcname="./dump.rdb")
        self.window.data["cache_rdb"] = c.kit.sha(c.CADDY)
        self.window.verify_cache()
        self.window.data["cache_rdb"] = "b" * 64
        with self.assertRaisesRegex(RuntimeError, "snapshot changed"):
            self.window.verify_cache()

    def test_retire_snapshot_before_apps_restart(self):
        self.window.data.update(phase="capturing", cache_rdb="a" * 64)
        with patch.object(
            c, "retire_snapshot", side_effect=RuntimeError("hash")
        ) as retire:
            with self.assertRaisesRegex(RuntimeError, "hash"):
                self.window.rollback()
        retire.assert_called_once_with(c.kit.CACHE, "a" * 64)
        self.docker.assert_called_once_with("start", c.kit.CACHE)
        self.assertEqual(self.window.data["phase"], "returning")

    def prepare_owner_return(self):
        manifest = self.window.bundle / "manifest.json"
        manifest.write_bytes(b"frozen")
        self.window.data.update(manifest=c.kit.sha(manifest), cache_rdb="b" * 64)
        self.window.mark("returned")
        self.enterContext(patch.object(c.kit, "verify", return_value="frozen"))
        self.enterContext(patch.object(self.window, "check_returned"))
        self.enterContext(patch.object(c, "memory_only", return_value=True))
        self.docker.side_effect = lambda *a: "true" if a[0] == "network" else ""
        current = {
            name: dict(
                State={"Status": "exited"},
                Image="img",
                HostConfig={"PortBindings": {}},
                NetworkSettings={"Networks": {c.ORIGINAL + "_private": {}}},
            )
            for name in c.PRIVATE
        }
        self.current.side_effect = lambda p: current if p == c.ORIGINAL else {}
        return current

    def test_owner_archive_preserves_failed_project(self):
        self.prepare_owner_return()
        self.assertEqual(c.select_project(), c.ORIGINAL)
        self.window.archive_owner()
        self.assertEqual(c.select_project(), c.RETRY)
        self.assertTrue((c.RUN / "returned-owner/backup/manifest.json").is_file())
        self.assertFalse(self.window.journal.exists())
        self.assertFalse(self.window.bundle.exists())
        self.assertEqual(
            [x.args[0] for x in self.docker.call_args_list], ["network", "volume"]
        )
        with patch.object(c, "PROJECT", c.RETRY):
            self.assertIn(c.RETRY, self.window.compose(private=True))

    def test_owner_archive_rejects_live_or_completed_target(self):
        current = self.prepare_owner_return()
        current["api"]["State"]["Status"] = "running"
        with self.assertRaises(RuntimeError):
            self.window.archive_owner()
        current["api"]["State"]["Status"] = "exited"
        self.window.data["baseline"] = "completed"
        self.window.mark("returned")
        with self.assertRaises(RuntimeError):
            self.window.archive_owner()
        self.assertTrue(self.window.journal.is_file())
        self.assertTrue(self.window.bundle.is_dir())

    def test_owner_archive_rejects_existing_retry(self):
        current = self.prepare_owner_return()
        self.current.side_effect = lambda p: current
        with self.assertRaisesRegex(RuntimeError, "Retry project"):
            self.window.archive_owner()
        self.assertTrue(self.window.journal.is_file())

    def test_interrupted_owner_archive_blocks_upgrade(self):
        (c.RUN / "archiving-owner").mkdir()
        with self.assertRaises(RuntimeError):
            c.select_project()

    def test_retry_uses_only_new_database_volume(self):
        mount = dict(
            Type="volume",
            Name=c.ORIGINAL + "_db",
            Destination="/var/lib/postgresql/data",
        )
        self.current.return_value = {
            "rs121-db": dict(
                Id="new",
                Image=c.kit.PROD_DB,
                State={"Running": True},
                NetworkSettings={"Networks": {c.RETRY + "_private": {}}},
                HostConfig={"PortBindings": {}},
                Mounts=[mount],
            )
        }
        (self.window.bundle / "1069.state").write_bytes(b'{"metric":"test"}')
        (self.window.bundle / "1069.dump").write_bytes(b"fresh")
        with (
            patch.object(c, "PROJECT", c.RETRY),
            patch.object(c.stage, "install_empty") as install,
        ):
            with self.assertRaisesRegex(RuntimeError, "Unexpected retry database"):
                self.window.install()
            install.assert_not_called()
            mount["Name"] = c.RETRY + "_db"
            self.window.install()
            install.assert_called_once_with("new", b"fresh", {b"metric": b"test"})

    def test_preflight_failure_never_stops(self):
        self.pre.side_effect = RuntimeError("images")
        with self.assertRaisesRegex(RuntimeError, "images"):
            self.window.upgrade(False)
        self.docker.assert_not_called()
        self.assertFalse(self.window.journal.exists())

    def test_automatic_return_before_activation(self):
        for phase in ("freezing", "capturing", "installing", "private", "ready"):
            with self.subTest(phase=phase):

                def fail():
                    self.window.mark(phase)
                    raise KeyboardInterrupt

                self.docker.reset_mock()
                with (
                    patch.object(self.window, "snapshot"),
                    patch.object(self.window, "isolate", fail),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.window.upgrade(False)
                self.assertEqual(self.window.data["phase"], "returned")
                self.assertEqual(
                    self.docker.call_args_list,
                    [call("start", s) for s in (c.kit.CACHE, *c.check_legacy.APPS)],
                )

    def test_changed_fingerprint_blocks_return(self):
        self.window.data.update(phase="ready", baseline="original")
        with (
            patch.object(self.window, "snapshot", return_value="changed"),
            self.assertRaisesRegex(RuntimeError, "changed"),
        ):
            self.window.rollback()
        self.docker.assert_not_called()

    def test_unexpected_service_blocks_return(self):
        self.window.mark("private")
        self.current.return_value = {"worker": {}}
        with self.assertRaisesRegex(RuntimeError, "live services"):
            self.window.rollback()
        self.docker.assert_not_called()

    def test_reject_return_after_boundary(self):
        for phase in ("activating", "routing", "live", "returned"):
            self.window.mark(phase)
            with self.assertRaisesRegex(RuntimeError, "blocked"):
                self.window.rollback()
        self.docker.assert_not_called()

    def test_failed_live_launch_never_restarts_old(self):
        self.window.data["baseline"] = "same"
        with (
            patch.object(self.window, "isolate"),
            patch.object(self.window, "frozen"),
            patch.object(self.window, "check_private"),
            patch.object(c, "check_route"),
            patch.object(self.window, "snapshot", return_value="same"),
            patch.object(self.window, "up", side_effect=RuntimeError("worker failed")),
            self.assertRaisesRegex(RuntimeError, "worker failed"),
        ):
            self.window.upgrade(False)
        self.assertEqual(self.window.data["phase"], "activating")
        self.docker.assert_not_called()
        self.assertEqual(c.CADDY.read_bytes(), b"old")

    def test_resume_route_without_restarting_services(self):
        self.window.mark("routing")
        self.current.return_value = {
            name: {"Image": "img", "State": {"Running": True}}
            for name in c.PRIVATE | c.LIVE
        }
        self.docker.return_value = "new"
        with patch.object(self.window, "frozen"), patch.object(self.window, "up") as up:
            self.window.finish()
            up.assert_not_called()
        self.assertEqual(c.CADDY.read_bytes(), b"new")
        self.assertEqual(self.window.data["phase"], "live")


if __name__ == "__main__":
    unittest.main()

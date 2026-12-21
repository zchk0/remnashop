"""Fault injection for the 0075 -> 1069 maintenance window. No Docker required."""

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

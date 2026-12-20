"""Offline integration tests using the Docker Compose parser, without a daemon."""

import base64
import contextlib
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import migrate_env as app

KEY = base64.b64encode(bytes([255]) * 32).decode()
FCM = {
    "project_id": "test-shop",
    "private_key": "one\ntwo\n",
    "client_email": "user@example.org",
}
SOURCE = f"""APP_CRYPT_KEY={KEY}
BOT_TOKEN=1234:test_bot
BOT_SECRET_TOKEN=fake_secret
BOT_OWNER_ID=123
BOT_SUPPORT_URL=https://t.me/support
TELEGRAM_WEBHOOK_DOMAIN=hook.example.org
APP_DOMAIN=shop.example.org
APP_VALUTIX_REPORT_TOKEN='abc$xyz # value'
TOBEVPN_ENABLED=true
TOBEVPN_FCM_SERVICE_ACCOUNT_JSON='{json.dumps(FCM)}'
TOBEVPN_ANONYMOUS_TRIAL_TRAFFIC_GB=2
REMNAWAVE_API_VERSION=3
REMNAWAVE_HOST=first.example.org,second.example.org
REMNAWAVE_TOKEN=fake_panel_token
REMNAWAVE_WEBHOOK_SECRET=fake_hook
DATABASE_PASSWORD=do_not_copy
REDIS_PASSWORD=do_not_copy
APP_JWT_SECRET=do_not_copy
REMNASHOP_IMAGE=do_not_copy
"""


class PrepareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "legacy.env"
        self.dest = self.root / ".env"
        self.source.write_bytes(SOURCE.encode())
        for v in ("external", "internal"):
            name = f"docker-compose.prod.{v}.yml"
            shutil.copyfile(app.ROOT / name, self.root / name)

    def test_roundtrip(self):
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            patch.dict(
                os.environ, {"APP_DOMAIN": "wrong.invalid", "BOT_TOKEN": "override"}
            ),
        ):
            app.prepare(self.source, self.root)
            original = self.dest.read_bytes()
            app.prepare(self.source, self.root)
        self.assertNotIn("do_not_copy", original.decode())
        self.assertEqual(self.dest.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), SOURCE.encode())
        self.assertNotIn("fake_", output.getvalue())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        fields = app.read_fields(
            self.dest,
            (
                *app.GENERATED,
                "TOBEVPN_FCM_SERVICE_ACCOUNT_JSON",
                "REMNAWAVE_HOST",
                "DEVICE_REMNAWAVE_HOST",
                "BOT_WEBHOOK_DOMAIN",
                "VALUTIX_REPORT_TOKEN",
                "APP_CRYPT_KEY",
                "BOT_TOKEN",
            ),
        )
        self.assertEqual(len({fields[k] for k in app.GENERATED}), 4)
        self.assertEqual(fields["BOT_TOKEN"], "1234:test_bot")
        self.assertEqual(fields["APP_CRYPT_KEY"], KEY)
        self.assertEqual(fields["BOT_WEBHOOK_DOMAIN"], "hook.example.org")
        self.assertEqual(fields["VALUTIX_REPORT_TOKEN"], "abc$xyz # value")
        self.assertEqual(fields["REMNAWAVE_HOST"], "first.example.org")
        self.assertEqual(
            fields["DEVICE_REMNAWAVE_HOST"], "first.example.org,second.example.org"
        )
        self.assertEqual(json.loads(fields["TOBEVPN_FCM_SERVICE_ACCOUNT_JSON"]), FCM)
        self.source.write_bytes(
            SOURCE.replace("fake_panel_token", "different").encode()
        )
        with self.assertRaisesRegex(ValueError, "REMNAWAVE_TOKEN"):
            app.prepare(self.source, self.root)
        self.assertEqual(self.dest.read_bytes(), original)

    def test_dry(self):
        self.source.write_text(
            SOURCE.replace(
                "BOT_SUPPORT_URL=https://t.me/support", "BOT_SUPPORT_USERNAME=support"
            )
            + "BOT_WEBHOOK_DOMAIN=relay.example.org\n"
        )
        app.prepare(self.source, self.root, dry_run=True)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".env.prepare-*")))

    def test_invalid_inputs(self):
        for bad in (
            SOURCE.replace("BOT_TOKEN=1234:test_bot", ""),
            SOURCE.replace(KEY, "invalid"),
            SOURCE.replace("=3\n", "=2\n"),
            SOURCE.replace(json.dumps(FCM), "{}"),
            SOURCE + "BOT_PROXY_URL=https://example.org\n",
        ):
            self.source.write_text(bad)
            with self.assertRaises(ValueError):
                app.prepare(self.source, self.root)
            self.assertFalse(self.dest.exists())

    def test_same_file(self):
        self.dest.write_bytes(SOURCE.encode())
        with self.assertRaises(ValueError):
            app.prepare(self.dest, self.root)
        self.assertEqual(self.dest.read_bytes(), SOURCE.encode())

    def test_invalid_stack(self):
        (self.root / "docker-compose.prod.internal.yml").write_text("services: [")
        with self.assertRaises(ValueError):
            app.prepare(self.source, self.root)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".env.prepare-*")))


if __name__ == "__main__":
    unittest.main()

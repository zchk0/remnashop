"""Offline checks for the maintenance window and bundle gates."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import recovery as kit
from recovery import check_legacy as legacy


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.images = {key: legacy.INDEX for key in legacy.APPS}
        self.images.update({kit.DB: kit.PROD_DB, kit.CACHE: kit.PROD_CACHE})
        self.running = {kit.DB}

    def docker(self, *args):
        if args[0] == "compose":
            self.assertEqual(args[2], "-aq")
            return args[-1]
        if args[0] == "image":
            return "amd64"
        service = args[-1]
        state = "running" if service in self.running else "exited"
        return state + " " + self.images[service]

    def cold(self, clients=b"0"):
        with (
            patch.object(legacy, "docker", self.docker),
            patch.object(kit.lab, "require_schema"),
            patch.object(kit.lab, "sql", return_value=clients),
            patch("builtins.print"),
        ):
            return kit.cold()

    def test_legacy_key(self):
        import base64

        key = base64.b64encode(bytes([255]) * 32)
        line = b"APP_CRYPT_KEY=" + key
        for valid in (line, b"export APP_CRYPT_KEY = '" + key + b"' # backup\r\n"):
            kit.validate_legacy_key(valid)
        for invalid in (b"", line.replace(b"/", b"_"), line[:-1], line + b"\n" + line):
            with self.assertRaisesRegex(ValueError, "standard Base64"):
                kit.validate_legacy_key(invalid)

    def test_inventory(self):
        self.assertEqual(len(self.cold()), 5)
        for service in (*legacy.APPS, kit.CACHE):
            self.running.add(service)
            with self.assertRaises(SystemExit):
                self.cold()
            self.running.remove(service)

    def test_image_changes(self):
        for service in self.images:
            with patch.dict(self.images, {service: legacy.PREVIOUS_INDEX}):
                with self.assertRaises((SystemExit, RuntimeError)):
                    self.cold()

    def test_database_client(self):
        with self.assertRaisesRegex(RuntimeError, "clients"):
            self.cold(b"1")

    def test_bundle_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            kit.record(folder / "manifest.json", {"kind": "frozen", "files": {}})
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                kit.verify(folder)
            kit.write(folder / "images.tar", b"modified")
            names = [
                "images.tar",
                "0075.json",
                "1069.json",
                "images.json",
                "deploy/shop.conf",
                "docker-compose.prod.internal.yml",
                "docker-compose.prod.external.yml",
            ]
            (folder / "manifest.json").write_text(
                json.dumps({"kind": "local", "files": dict.fromkeys(names, "0" * 64)})
            )
            with self.assertRaisesRegex(ValueError, "Bundle mismatch"):
                kit.verify(folder)

    def test_wrong_target(self):
        with patch.object(
            kit.lab, "docker", side_effect=[b"db", b"remnashop-db wrong"]
        ):
            with self.assertRaisesRegex(RuntimeError, "Wrong service"):
                kit.install(Path("."))

    def test_multiple_containers(self):
        with patch.object(kit.lab, "docker", return_value=b"db\nworker"):
            with self.assertRaisesRegex(RuntimeError, "only rs121-db"):
                kit.install(Path("."))


if __name__ == "__main__":
    unittest.main()

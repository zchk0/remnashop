import importlib.util
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("standard", ROOT / "deploy/standard.py")
standard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standard)


class StandardTests(unittest.TestCase):
    def test_unknown_image_refused(self):
        with self.assertRaises(SystemExit):
            standard.pinned(b"image: another/repo:latest")

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose required")
    def test_real_compose(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in (
                "docker-compose.prod.external.yml",
                "docker-compose.caddy.yml",
                "docker-compose.yml",
            ):
                shutil.copyfile(ROOT / name, root / name)
            text = (root / "docker-compose.yml").read_text()
            keys = set(re.findall(r"\$\{([A-Z_0-9]+):\?", text))
            (root / ".env").write_text(
                "FORK_RELEASE=v1.2.1-zchk1\n"
                + "".join(f"{key}=example\n" for key in keys)
            )
            original = standard.config(
                root,
                "-p",
                standard.PROJECT,
                "-f",
                "docker-compose.prod.external.yml",
                "-f",
                "docker-compose.caddy.yml",
            )
            default = standard.config(root)
            standard.compare(original, default)
            default["volumes"]["db"]["name"] = "empty"
            with self.assertRaises(SystemExit):
                standard.compare(original, default)

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose required")
    def test_pin_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "docker-compose.yml"
            body = (
                'x-build: &build\n  image: "${REMNASHOP_IMAGE:-ghcr.io/zchk0/remnashop:latest}"\n'
                "services:\n"
                + "".join(f"  {name}:\n    <<: *build\n" for name in standard.APPS)
            )
            path.write_text(body)
            original = standard.run

            def execute(*args, **kwargs):
                if args[1] == "inspect":
                    return "exited"
                return original(*args, **kwargs)

            with patch.multiple(standard, OLD=root, RUN=root, run=execute):
                standard.pin()
                standard.pin()
            self.assertEqual((root / "legacy-compose.before-pin").read_text(), body)
            self.assertIn(standard.LEGACY, path.read_text())

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "deploy/update-zchk2.py"
spec = importlib.util.spec_from_file_location("update_zchk2", path)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        names = (*release.SUFFIX, *release.INFRA)
        old = {name: "sha256:" + name for name in names}
        self.enterContext(patch.object(release, "check_files", return_value=old))
        self.enterContext(patch.object(release, "check_hotfix"))
        self.enterContext(
            patch.object(release, "image_id", side_effect=lambda ref: "sha256:" + ref.split(":")[1])
        )
        self.enterContext(
            patch.object(release, "prepare", return_value=dict.fromkeys(release.SUFFIX, "new"))
        )
        self.snapshot = self.enterContext(patch.object(release, "snapshot"))
        self.command = self.enterContext(patch.object(release.subprocess, "run"))
        self.enterContext(
            patch.object(
                release,
                "run",
                side_effect=lambda *args: '{"status":"ready"}'
                if "wget" in args
                else release.QUOTE_SHA,
            )
        )
        self.inspect = self.enterContext(
            patch.object(release, "inspect_service", side_effect=self.container)
        )

    def container(self, name, images, **kwargs):
        mounts = (
            []
            if "new" in images
            else [{"Destination": release.MODULE, "Source": str(release.HOTFIX / "fork_quotes.py")}]
        )
        return {"Id": name, "Mounts": mounts}

    def test_check_does_not_restart_or_dump(self):
        release.update("check")
        self.command.assert_not_called()
        self.snapshot.assert_not_called()

    def test_only_live_applications_recreated_without_hotfix(self):
        release.update("apply")
        self.snapshot.assert_called_once_with("rs121-db")
        self.command.assert_called_once()
        cmd = self.command.call_args.args[0]
        self.assertIn(str(release.OVERLAY), cmd)
        self.assertNotIn(str(release.HOTFIX / "quotes.yml"), cmd)
        self.assertIn("--no-deps", cmd)
        self.assertEqual(set(cmd[-5:]), {"api", "tobevpn", "telegram", "worker", "scheduler"})

    def test_failed_dump_blocks_update(self):
        self.snapshot.side_effect = RuntimeError("archive")
        with self.assertRaises(RuntimeError):
            release.update("apply")
        self.command.assert_not_called()

    def test_unexpected_api_mount_blocks_update(self):
        self.inspect.side_effect = lambda name, *args: {"Id": name, "Mounts": []}
        with self.assertRaises(SystemExit):
            release.update("apply")
        self.command.assert_not_called()

    def test_rollback_restores_previous_overlay(self):
        with patch.object(release, "OVERLAY") as overlay:
            overlay.read_bytes.return_value = release.json.dumps(
                {"services": {name: {"image": "repo:" + name} for name in release.SUFFIX}}
            )
            release.update("rollback")
        self.assertIn(str(release.HOTFIX / "quotes.yml"), self.command.call_args.args[0])
        self.snapshot.assert_not_called()

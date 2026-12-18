import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import oj_ops as ops


class OperationsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Path(tmp.name) / "store"
        root = Path(tmp.name) / "repo"
        for name in (*ops.DATA, "backups"):
            (root / name).mkdir(parents=True)
        store.mkdir()
        self.env = b"POSTGRES_PASSWORD='a b#c'\n"
        (root / ".env").write_bytes(self.env)
        (root / "uploads" / "해설.pdf").write_bytes(b"editorial")
        (root / "problems" / "1110").mkdir()
        (root / "backups" / "old.zip").write_bytes(b"old")
        patcher = patch.multiple(ops, ROOT=root, STORE=store, LIVE=store / "live", ENV=root / ".env")
        patcher.start()
        self.addCleanup(patcher.stop)

    def snapshot(self):
        def fake(*args, **kwargs):
            if "pg_dump" in args:
                kwargs["stdout"].write(b"test database")

        with patch.object(ops, "compose", side_effect=fake):
            return ops.snapshot(ops.ROOT, "test")

    def test_copy_and_detect_tampering(self):
        folder = self.snapshot()
        with patch.object(ops, "configuration", return_value=ops.LIVE):
            ops.separate(folder)
        self.assertTrue(ops.ENV.read_bytes().startswith(self.env))
        self.assertEqual(ops.ENV.stat().st_mode & 0o777, 0o600)
        for name in (*ops.DATA, "backups"):
            self.assertEqual(ops.inventory(ops.ROOT, [name]), ops.inventory(ops.LIVE, [name]))
        (folder / "database.dump").write_bytes(b"corrupt")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            ops.verify(folder)

    def test_config_failure_keeps_original(self):
        folder = self.snapshot()
        with patch.object(ops, "configuration", return_value=ops.ROOT):
            with self.assertRaises(RuntimeError):
                ops.separate(folder)
        self.assertEqual(self.env, ops.ENV.read_bytes())
        with self.assertRaises(RuntimeError):
            ops.separate(folder)

    def test_refuse_symlinks_and_existing_settings(self):
        (ops.ROOT / "uploads" / "outside").symlink_to(ops.ENV)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            self.snapshot()
        with self.assertRaises(RuntimeError):
            ops.updated_env(b"export OJ_DATA_ROOT = /existing")

    def test_failed_backup_starts_only_original_containers(self):
        with patch.object(ops, "check", return_value=(ops.ROOT, "db", {"1110"}, [])), \
                patch.object(ops, "idle", return_value=True), \
                patch.object(ops, "output", side_effect=["web-id", "a\nb\nc\nd", ""]), \
                patch.object(ops, "compose") as compose, \
                patch.object(ops, "snapshot", side_effect=OSError("disk full")), \
                patch.object(ops.subprocess, "run") as run:
            with self.assertRaises(OSError):
                ops.maintain("backup")
            run.assert_called_once_with([*ops.DOCKER, "start", "web-id", "a", "b", "c", "d"], check=True)
            self.assertEqual([c.args[0] for c in compose.call_args_list], ["stop", "stop"])

    def test_busy_queue_does_not_stop_services(self):
        with patch.object(ops, "check", return_value=(ops.ROOT, "db", {"1110"}, [])), \
                patch.object(ops, "idle", return_value=False), patch.object(ops, "compose") as compose:
            with self.assertRaisesRegex(RuntimeError, "queue"):
                ops.maintain("backup")
            compose.assert_not_called()

import fcntl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import probe


class StorageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_only_disposable_logs_between_checks(self):
        backend = self.root / "backend.jsonl"
        cli = self.root / "cli.jsonl"
        other = self.root / "unrelated"
        backend.write_bytes(b"x" * 1048576)
        cli.write_bytes(b"small")
        other.write_bytes(b"y" * 1048576)
        with patch.object(probe, "LOG_DIR", self.root):
            with patch.dict("os.environ", {"DOBBY_LOG_ROOT": str(self.root)}):
                with (self.root / "backend.jsonl.lock").open("w") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self.assertEqual(probe.emit(self.root, 100, "ok"), 0)
                self.assertEqual(probe.emit(self.root, 101, "down"), 1048576)
        self.assertEqual(backend.stat().st_size, 0)
        self.assertEqual(cli.read_bytes(), b"small")
        self.assertEqual(other.stat().st_size, 1048576)

    def test_links_are_not_truncated(self):
        other = self.root / "other"
        other.write_bytes(b"x" * 1048576)
        (self.root / "backend.jsonl").symlink_to(other)
        (self.root / "cli.jsonl").hardlink_to(other)
        self.assertEqual(probe.trim_logs(self.root), 0)
        self.assertEqual(other.stat().st_size, 1048576)

    def test_age_count_and_unrelated_files(self):
        (self.root / "config.json").write_text("{}")
        for t in range(150):
            probe.emit(self.root, t, "ok")
        self.assertEqual(len(list(self.root.glob("[0-9]*.json"))), 128)
        probe.emit(self.root, 3749, "ok")
        self.assertEqual(
            {p.name for p in self.root.iterdir()}, {"config.json", "149.json", "3749.json"}
        )


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.state = {"state": "IDLE", "vpn_active": False, "cleanup_complete": True}
        for target in ("subprocess.Popen", "cli", "os.listdir"):
            patcher = patch("probe." + target)
            setattr(self, target.split(".")[-1], patcher.start())
            self.addCleanup(patcher.stop)
        self.cli.return_value = self.state
        self.process = self.Popen.return_value
        self.process.poll.return_value = None
        self.process.wait.return_value = 0
        self.listdir.return_value = range(128)
        self.backend = probe.Backend()

    def test_only_at_threshold(self):
        self.listdir.return_value = range(127)
        self.assertFalse(self.backend.between_cycles())
        self.process.terminate.assert_not_called()
        self.listdir.return_value = range(128)
        self.assertTrue(self.backend.between_cycles())
        self.process.terminate.assert_called_once()
        self.process.wait.assert_called_once_with(timeout=15)
        self.assertEqual(self.Popen.call_count, 2)
        self.assertEqual(self.cli.call_count, 3)

    def test_no_restart_if_uncertain(self):
        for key, value in (("vpn_active", True), ("cleanup_complete", False),
                           ("recovering", True), ("pending_target", {})):
            self.cli.return_value = {**self.state, key: value}
            with self.assertRaises(probe.Fault):
                self.backend.between_cycles()
        self.process.terminate.assert_not_called()

    def test_shutdown_error_stops_cycle(self):
        self.process.wait.return_value = 1
        with self.assertRaises(probe.Fault):
            self.backend.between_cycles()
        self.Popen.assert_called_once()

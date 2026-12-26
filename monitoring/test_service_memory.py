import tempfile
import unittest
from pathlib import Path

from service_memory import collect, working_set


class ServiceMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def row(self, digit, project, service, systemd=True):
        token = digit * 64
        group = (
            self.root / "system.slice" / f"docker-{token}.scope"
            if systemd
            else self.root / "docker" / token
        )
        group.mkdir(parents=True)
        (group / "memory.current").write_text("109")
        (group / "memory.stat").write_text("anon 70\ninactive_file 9\n")
        return f"{token}|{project}|{service}"

    def test_isolate_projects_and_sum_replicas(self):
        rows = [
            self.row("a", "shop", "remnashop"),
            self.row("b", "shop", "remnashop-taskiq-worker"),
            self.row("c", "shop", "remnashop-taskiq-scheduler"),
            self.row("d", "vpn", "probe", False),
            self.row("e", "private", "remnashop"),
            self.row("f", "", ""),
        ]
        self.assertEqual(
            collect(rows, "shop", "vpn", self.root),
            {"bot": 100, "jobs": 200, "probe": 100, "other": 200},
        )

    def test_incomplete_or_untrusted_input_is_rejected(self):
        with self.assertRaises(ValueError):
            working_set(self.root, "../invalid")
        with self.assertRaises(ValueError):
            collect([], "shop", "vpn", self.root)
        with self.assertRaises(FileNotFoundError):
            collect(["a" * 64 + "|shop|remnashop"], "shop", "vpn", self.root)

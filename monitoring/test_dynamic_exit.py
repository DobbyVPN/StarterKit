"""Offline checks for dynamic exits and legacy sequence migration."""

import json
import tempfile
import unittest
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import patch

import ip_check
import probe
import sequence
from src.monitoring.engine import accept, valid
from test_monitor import Backend, EXIT, HOST, NOW

OTHER = ip_address("192.0.2.3")


class DynamicTests(unittest.TestCase):
    def measure(self, via, before=HOST, after=HOST, fail=None):
        backend = Backend()
        backend.fail = fail
        read = iter([before, via, after]).__next__
        report = probe.checked_result("XRAY", probe.DYNAMIC, read, backend, None)
        self.assertFalse(backend.live)
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, report)
            raw = (Path(tmp) / f"{NOW}.json").read_text()
            self.assertNotIn("192.0.2.", raw)
            row = json.loads(raw)
            self.assertTrue(valid("XRAY", row))
            return row

    def test_dynamic_and_fallback(self):
        for ip in (EXIT, OTHER):
            self.assertEqual(self.measure(ip)["result"], "ok")
        base = dict(primary=HOST, backup=HOST)
        row = self.measure(dict(primary="tcp", backup=EXIT), base, base)
        self.assertEqual(row["result"], "ok")
        self.assertEqual(self.measure(HOST, fail=probe.TunnelFailed())["result"], "down")
        different = dict(primary=EXIT, backup=OTHER)
        self.assertEqual(self.measure(different, base, base)["result"], "ok")

    def test_incomplete_or_ambiguous(self):
        for stage in range(3):
            values = [EXIT, HOST, HOST]
            values[stage] = "dns_timeout"
            self.assertEqual(self.measure(*values)["result"], "control")
        self.assertEqual(self.measure(EXIT, after=OTHER)["result"], "control")
        cross = self.measure(dict(backup=EXIT), dict(primary=HOST), dict(primary=HOST))
        self.assertEqual(cross["result"], "control")
        base = dict(primary=HOST, backup=HOST)
        changed = dict(primary=HOST, backup=OTHER)
        via = dict(primary=EXIT, backup=EXIT)
        self.assertEqual(self.measure(via, base, changed)["result"], "control")

    def test_direct_wins_and_recovery_requires_two_successes(self):
        base = dict(primary=HOST, backup=HOST)
        direct = self.measure(dict(primary=EXIT, backup=HOST), base, base)
        self.assertTrue(direct["direct"])
        self.assertEqual(direct["result"], "exit")
        unknown = self.measure("invalid")
        state = {}
        rows = [direct, direct, unknown, self.measure(EXIT), self.measure(OTHER)]
        for i, row in enumerate(rows):
            accept(state, "XRAY", dict(row, at=NOW + i), 300)
            self.assertEqual(bool(state.get("vpn")), i in (1, 2, 3))

    def test_only_configured_observers(self):
        with patch.dict("os.environ", CONTROL_BACKUP_URL="https://backup.invalid"), patch.object(
            ip_check, "bounded", return_value=HOST
        ) as fetch:
            self.assertEqual(set(ip_check.reader("https://example.org")()), {"primary", "backup"})
            self.assertCountEqual([c.args for c in fetch.call_args_list],
                                  [("https://example.org", 4), ("https://backup.invalid", 4)])

    def test_migration_preserves_literal_pins(self):
        example = Path(__file__).with_name("sequence.example.json")
        data = json.loads(example.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sequence.json"
            for mode in ("cloudflare_warp", "dynamic"):
                data["profiles"][0]["exit"] = mode
                path.write_text(json.dumps(data))
                jobs = list(sequence.load(path).values())
                self.assertEqual(jobs[0][1], probe.DYNAMIC)
                self.assertEqual(jobs[1:], list(sequence.load(example).values())[1:])

"""Simulated HTTPS responses and CLI only."""

import json
import subprocess
import tempfile
import unittest
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import patch

import ip_check
import probe
import sequence
from src.monitoring.engine import accept, valid, vpn_detail
from test_monitor import Backend, EXIT, HOST, NOW

OTHER = ip_address("192.0.2.3")
BASE = dict(primary=HOST, warp=ip_check.Trace(HOST, False))
VPN = dict(primary=EXIT, warp=ip_check.Trace(OTHER, True))


class WarpTests(unittest.TestCase):
    def measure(self, via, before=BASE, after=BASE, fail=None):
        backend = Backend()
        backend.fail = fail
        read = iter([before, via, after]).__next__
        report = probe.checked_result("XRAY", ip_check.WARP, read, backend, None)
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
            self.assertEqual(self.measure(dict(VPN, primary=ip))["result"], "ok")
        base = dict(BASE, backup=HOST)
        row = self.measure(dict(VPN, primary="tcp", backup=EXIT), base, base)
        self.assertEqual(row["result"], "ok")
        self.assertEqual(self.measure(dict(VPN, primary="tcp"))["result"], "control")
        self.assertEqual(self.measure(BASE, fail=probe.TunnelFailed())["result"], "down")

    def test_incomplete_or_ambiguous(self):
        for stage in range(3):
            values = [VPN, BASE, BASE]
            values[stage] = dict(values[stage], warp="dns_timeout")
            self.assertEqual(self.measure(*values)["result"], "control")
        self.assertEqual(self.measure(VPN, dict(BASE, warp=VPN["warp"]), dict(BASE, warp=VPN["warp"]))["result"], "control")
        for after in (dict(BASE, primary=OTHER), dict(BASE, warp=ip_check.Trace(OTHER, False))):
            self.assertEqual(self.measure(VPN, after=after)["result"], "control")

    def test_direct_wins(self):
        for via in (BASE, dict(BASE, warp="tls"), dict(VPN, primary=HOST),
                    dict(VPN, warp=ip_check.Trace(HOST, False))):
            self.assertTrue(self.measure(via)["direct"])

    def test_off_and_recovery(self):
        off = self.measure(dict(VPN, warp=ip_check.Trace(OTHER, False)))
        self.assertEqual(off["result"], "exit")
        unknown = self.measure(dict(VPN, warp="invalid"))
        ok = self.measure(VPN)
        state = {}
        for i, row in enumerate([off, off, unknown, ok, ok]):
            accept(state, "XRAY", dict(row, at=NOW + i), 300)
            if i == 1:
                self.assertIn("без Cloudflare WARP", vpn_detail({"XRAY": state}))
            self.assertEqual(bool(state.get("vpn")), i in (1, 2, 3))

    def test_trace_parser(self):
        body = b"ip=192.0.2.1\nwarp=on\nloc=XX\n"
        for bad in (body + b"warp=off", body.replace(b"on", b"unknown"), b"warp=on"):
            with self.assertRaises(ValueError):
                ip_check.parse_trace(bad, 4)
        line = ip_check.parse_trace(body, 4).encode()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, line)):
            self.assertEqual(ip_check.bounded(ip_check.TRACE), ip_check.Trace(HOST, True))

    def test_opt_in_only(self):
        example = Path(__file__).with_name("sequence.example.json")
        data = json.loads(example.read_text())
        data["profiles"][0]["exit"] = ip_check.WARP
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sequence.json"
            path.write_text(json.dumps(data))
            jobs = list(sequence.load(path).values())
            self.assertEqual(jobs[0][1], ip_check.WARP)
            self.assertEqual(jobs[1:], list(sequence.load(example).values())[1:])
        with patch.dict("os.environ", CONTROL_BACKUP_URL=""), patch.object(
            ip_check, "bounded", return_value=HOST
        ):
            self.assertEqual(set(ip_check.reader("https://example.org", warp=True)()), {"primary", "warp"})
            self.assertEqual(set(ip_check.reader("https://example.org")()), {"primary"})

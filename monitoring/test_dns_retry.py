"""Offline regression tests for one same-tunnel retry after a shared DNS failure."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import ip_check
import probe
from src.monitoring.engine import accept, valid
from src.monitoring.quality import quality
from test_monitor import Backend, EXIT, HOST, NOW


FAILED = {"primary": "dns", "backup": ip_check.Retried("dns_timeout"), "country": "dns"}
OK = {"primary": EXIT, "backup": EXIT, "country": ip_check.Location(EXIT, "DE")}


class RetryTests(unittest.TestCase):
    def measure(self, first, second=None, restored=HOST):
        backend = Backend()
        samples = [first] if second is None else [first, second]
        direct = iter([HOST, restored])

        def read(*, country=False):
            self.assertEqual(country, backend.live)
            if country:
                return samples.pop(0)
            return dict.fromkeys(("primary", "backup"), next(direct))

        with (
            patch("probe.time.sleep") as wait,
            patch("probe.time.monotonic_ns", side_effect=[0, 4_000_000_000]),
        ):
            report = probe.checked_result("XRAY", probe.NON_RU, read, backend, None)
        self.assertFalse(backend.live)
        actions = [args[0] for args in backend.calls]
        self.assertEqual(actions.count("start"), 1)
        self.assertEqual(actions.count("stop"), 1)
        self.assertEqual(
            wait.call_args_list, [call(0.5)] + ([call(1)] if second else [])
        )
        self.assertFalse(samples)
        return report

    def test_confirmed_retry_and_legacy_metrics(self):
        report = self.measure(
            FAILED,
            OK
            | {
                "primary": ip_check.Resolved(EXIT, 3_900_000_000),
                "backup": ip_check.Resolved(EXIT, 3_300_000_000),
            },
        )
        self.assertEqual(report.result, "ok")
        self.assertEqual(report.issues, {})
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(os.environ, DOBBY_PROBE_TIMING="1"),
        ):
            probe.emit(Path(root), NOW, report)
            row = json.loads((Path(root) / f"{NOW}.json").read_text())
        self.assertEqual(set(row), {"at", "result", "timing", "dns_retry_ms", "non_ru"})
        self.assertEqual(row["dns_retry_ms"], 3300)
        self.assertEqual(row["timing"][1:], [4000, 1])
        self.assertTrue(valid("XRAY", row))
        for bad in (False, 4001, -1, "secret"):
            self.assertFalse(valid("XRAY", row | {"dns_retry_ms": bad}))
        self.assertFalse(valid("XRAY", {"at": NOW, "result": "ok", "dns_retry_ms": 1}))
        self.assertFalse(valid("XRAY", row | {"timing": [1, 4000, 0]}))
        state = {}
        accept(state, "XRAY", {"at": NOW - 120, "result": "ok"}, 330)
        accept(state, "XRAY", row, 330)
        accept(
            state,
            "XRAY",
            row | {"at": NOW + 120, "dns_retry_ms": 0, "result": "control"},
            330,
        )
        text = "\n".join(quality([state], NOW + 120))
        self.assertIn("сбоя DNS за сутки — 2", text)
        self.assertIn("при повторе — 1", text)
        self.assertIn("3300 мс", text)
        self.assertNotIn("повторе", str(quality([state], NOW + 86521)))

    def test_only_complete_dns_failure_and_once(self):
        for first in (
            OK,
            FAILED | {"primary": EXIT},
            FAILED | {"country": "tls"},
            FAILED | {"backup": "http_503"},
            {"primary": "dns", "country": "dns"},
        ):
            self.assertIsNone(self.measure(first).dns_retry_ms)
        report = self.measure(FAILED, FAILED)
        self.assertEqual(report.result, "control")
        self.assertEqual(report.dns_retry_ms, 0)
        self.assertEqual(report.issues["backup"], ["vpn", "dns_timeout"])

    def test_retry_cannot_override_routing_or_location_failures(self):
        self.assertTrue(self.measure(FAILED, OK | {"primary": HOST}).direct)
        ru = self.measure(FAILED, OK | {"country": ip_check.Location(EXIT, "RU")})
        self.assertEqual(ru.result, "exit")
        self.assertEqual(ru.issues["country"], ["vpn", "ru"])
        self.assertTrue(self.measure(FAILED, OK, restored=EXIT).unsafe)
        self.assertEqual(
            self.measure(FAILED, OK | {"country": "tls"}).result, "control"
        )

    def test_helper_preserves_dns_time_and_timeout_phase(self):
        proc = subprocess.CompletedProcess(
            [], 0, f"dns\ndns\ntcp:987\ntls\n{EXIT}\n".encode()
        )
        with patch("ip_check.subprocess.run", return_value=proc):
            self.assertEqual(
                ip_check.bounded("https://example.org"),
                ip_check.Resolved(ip_check.Retried(EXIT), 987),
            )
        timeout = subprocess.TimeoutExpired([], 6, output=b"dns\ntcp:345\n")
        with patch("ip_check.subprocess.run", side_effect=timeout):
            self.assertEqual(
                ip_check.bounded("https://example.org"), ip_check.Resolved("tcp", 345)
            )

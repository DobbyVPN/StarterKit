"""Offline route evidence fixtures. No sockets or real DNS queries."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dns_path
import ip_check
import probe
from src.monitoring.engine import valid
from src.monitoring.evidence import appendix, calls_text
from src.monitoring.observer import read_record
from test_monitor import NOW


class DnsPath(unittest.TestCase):
    def test_only_events_during_the_matching_request(self):
        events = [
            (99, "cf", "q@eth0"),
            (110, "ipify", "c@eth0"),
            (120, "cf", "q@dobby233"),
            (121, "cf", "q@dobby233"),
            (200, "cf", "c@dobby233"),
            (201, "cf", "q@dobby233"),
            (300, "cf", "c@eth0"),
        ]
        self.assertEqual(
            dns_path.paths("cf", [(100, 200), (200, 300)], events),
            ["q@dobby233", "c@dobby233,q@dobby233"],
        )
        self.assertEqual(dns_path.paths("aws", [(100, 200)], events), [""])

    def test_roundtrip(self):
        detail = ["ipify", "dns", "dns", "EAI_AGAIN", 2020, [1005, 1002]]
        answer = ip_check.Measured("dns", detail, ((10, 20), (20, 30)))
        events = [(11, "ipify", "q@dobby233"), (21, "ipify", "c@dobby233")]
        with (
            patch.dict("os.environ", CONTROL_BACKUP_URL=""),
            patch.object(dns_path, "open_observer", return_value=None),
            patch.object(dns_path, "read_events", return_value=events),
            patch.object(ip_check, "bounded", return_value=answer),
        ):
            report = probe.Report(result="control")
            report.observe(ip_check.reader("https://api.ipify.org/"), "vpn")
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, report)
            row = read_record(Path(tmp) / f"{NOW}.json")
        self.assertTrue(valid("XRAY.a", row))
        self.assertEqual(row["dns_paths"], [["q@dobby233", "c@dobby233"]])
        card = appendix(
            {"XRAY.a": {"control_evidence": row}}, ["XRAY.a"], False, "control"
        )
        for text in (
            "EAI_AGAIN",
            "Quad9 9.9.9.9 через dobby233, 1005 мс",
            "Cloudflare 1.1.1.1 через dobby233, 1002 мс",
        ):
            self.assertIn(text, card)
        for bad in (
            None,
            [[]],
            [["", "", ""]],
            [["q@private", ""]],
            [["q@eth0", "<b>"]],
            [["c@eth0", 1]],
            [["q@eth0,c@eth0,q@eth0", ""]],
        ):
            self.assertFalse(valid("XRAY", dict(row, dns_paths=bad)))
        row.pop("dns_paths")
        self.assertTrue(valid("XRAY", row))
        self.assertIn("не подтверждены", calls_text(row))
        self.assertNotIn("9.9.9.9", calls_text(row))
        self.assertFalse(valid("XRAY", {"result": "ok", "at": NOW, "dns_paths": []}))

    def test_no_path_claim_on_unrelated_tls_failure(self):
        row = dict(
            at=NOW,
            result="control",
            stub=True,
            calls=[["vpn", "country", "cf", "tls", "tls", "SSL", 700, [100]]],
            dns_paths=[["q@dobby233"]],
        )
        self.assertTrue(valid("XRAY", row))
        self.assertNotIn("DNS", calls_text(row))
        self.assertNotIn("Quad9", calls_text(row))

    def test_bounded_report_and_opt_in(self):
        with patch.dict("os.environ", DOBBY_PROBE_DNS_PATH="0"):
            self.assertIsNone(dns_path.open_observer())
        self.assertEqual(dns_path.read_events(None, 0), [])
        calls = [
            [
                "before",
                "primary",
                "ipify",
                "response",
                "response_timeout",
                "ECONNREFUSED",
                120000,
                [120000, 120000],
            ]
        ] * 10
        paths = [["q@dobby123456,c@dobby123456"] * 2] * 10
        report = probe.Report(
            "control",
            calls=calls,
            dns_paths=paths,
            cycle=NOW,
            non_ru={"ip": "unknown", "after": "restored", "country": None},
            issues=dict.fromkeys(
                ["primary", "backup", "country"], ["vpn", "response_timeout"]
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, report)
            row = read_record(Path(tmp) / f"{NOW}.json")
        self.assertTrue(valid("XRAY", row))
        self.assertNotIn("1.1.1.1", json.dumps(row))

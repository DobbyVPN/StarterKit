"""No DNS, CLI, Telegram, or live targets."""

import json
import socket
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ip_check
import probe
from src.monitoring.engine import valid
from src.monitoring.ip_status import explain
from test_monitor import Backend, EXIT, HOST, NOW


def pair(primary, backup):
    return {"primary": primary, "backup": backup}


class AddressChecks(unittest.TestCase):
    def run_check(self, *samples, fail=None):
        backend = Backend()
        backend.fail = fail
        result = probe.checked_result("XRAY", str(EXIT), iter(samples).__next__, backend, None)
        self.assertFalse(backend.live)
        return result

    def test_direct_evidence_is_comparable_and_private(self):
        from ipaddress import ip_address
        third = ip_address("192.0.2.3")
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_check(HOST, HOST, HOST)
            probe.emit(Path(tmp), NOW, result)
            row = json.loads((Path(tmp) / f"{NOW}.json").read_text())
            self.assertEqual(row, {"at": NOW, "result": "exit", "direct": True})
            self.assertTrue(valid("XRAY", row))
            self.assertFalse(valid("XRAY", row | {"direct": 1}))
            self.assertFalse(valid("XRAY", row | {"result": "ok"}))
            self.assertFalse(valid("HTTPS", row))
        self.assertFalse(self.run_check(HOST, third, HOST).direct)
        self.assertFalse(self.run_check(HOST, HOST, third).direct)
        self.assertFalse(self.run_check(pair(HOST, "tcp"), pair("tcp", HOST), pair(HOST, HOST)).direct)

    def test_backup_covers_only_a_complete_path(self):
        for source in ("primary", "backup"):
            samples = [pair(ip, ip) for ip in (HOST, EXIT, HOST)]
            for sample in samples:
                sample[source] = "dns_timeout"
            result = self.run_check(*samples)
            self.assertEqual(result.result, "ok")
            self.assertEqual(result.issues, {source: ["before", "dns_timeout"]})
        mixed = self.run_check(pair(HOST, "tcp"), pair("tls", EXIT), pair(HOST, HOST))
        self.assertEqual(mixed.result, "control")

    def test_no_mismatch_or_start_failure_hidden(self):
        for sample in (pair(HOST, EXIT), pair(EXIT, HOST), pair("tcp", HOST)):
            self.assertEqual(
                self.run_check(pair(HOST, HOST), sample, pair(HOST, HOST)).result, "exit"
            )
        result = self.run_check(HOST, HOST, fail=probe.TunnelFailed())
        self.assertEqual(result.result, "down")

    def test_diagnostics_and_cleanup(self):
        failed = pair("dns_timeout", "http_503")
        for stage, samples in (
            ("before", [failed]),
            ("vpn", [pair(HOST, HOST), failed, pair(HOST, HOST)]),
            ("after", [pair(HOST, HOST), pair(EXIT, EXIT), failed]),
        ):
            report = self.run_check(*samples)
            self.assertEqual(report.result, "control")
            self.assertEqual(report.unsafe, stage == "after")
            self.assertEqual(report.issues, pair([stage, "dns_timeout"], [stage, "http_503"]))
        report = self.run_check(pair(HOST, HOST), pair(EXIT, EXIT), pair(EXIT, HOST))
        self.assertTrue(report.unsafe)
        self.assertEqual(report.result, "control")
        self.assertEqual(report.issues["primary"], ["after", "changed"])

    def test_mismatch_and_changed_direct_ip(self):
        report = self.run_check(HOST, HOST, EXIT)
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, report)
            row = json.loads((Path(tmp) / f"{NOW}.json").read_text())
        self.assertTrue(valid("XRAY", row))
        self.assertTrue(row["unverified"])
        self.assertEqual(row["result"], "exit")

    def test_no_arbitrary_text(self):
        secret = "https://example.invalid/secret?key=192.0.2.1"
        result = self.run_check(pair(secret, "http_500 " + secret))
        self.assertNotIn(secret, str(result))
        for invalid in [secret, 123, [], {}, "http_900", "dns\n"]:
            row = dict(at=NOW, result="control", issues={"primary": ["before", invalid]})
            self.assertFalse(valid("XRAY", row))
        self.assertTrue(valid("XRAY", dict(at=NOW, result="control")))

    def test_bounded_dns_and_safe_causes(self):
        url = "https://test.invalid/"
        with patch(
            "ip_check.socket.getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "private")
        ):
            self.assertEqual(ip_check.fetch(url, lambda _: None), "dns")
        for stage, cause in [
            ("dns", "dns_timeout"),
            ("tcp", "tcp"),
            ("tls", "tls"),
            ("response", "response_timeout"),
            ("", "unknown"),
        ]:
            failure = subprocess.TimeoutExpired("helper", 6, output=stage.encode())
            with patch("ip_check.subprocess.run", side_effect=failure) as child:
                self.assertEqual(ip_check.bounded(url), cause)
                self.assertEqual(child.call_args.kwargs["timeout"], 6)
        with (
            patch("ip_check.socket.getaddrinfo", return_value=[(0, 0, 0, 0, None)]),
            patch("ip_check.socket.socket"),
            patch("ip_check.ssl.create_default_context") as ctx,
            patch("ip_check.http.client.HTTPResponse") as response,
        ):
            reply = response.return_value.__enter__.return_value
            reply.status = 503
            self.assertEqual(ip_check.fetch(url, lambda _: None), "http_503")
            reply.status, reply.length = 200, 0
            reply.read.return_value = b"secret"
            self.assertEqual(ip_check.fetch(url, lambda _: None), "invalid")
            reply.read.return_value = b"192.0.2.1\n"
            self.assertEqual(ip_check.fetch(url, lambda _: None), str(HOST))
            ctx.return_value.wrap_socket.side_effect = ssl.SSLError("secret")
            self.assertEqual(ip_check.fetch(url, lambda _: None), "tls")
        self.assertIn("HTTP 503", explain({"primary": ["before", "http_503"]}))

    def test_independent_hosts_and_bounded_parallel_reader(self):
        with patch.dict("os.environ", {"CONTROL_BACKUP_URL": "https://backup.invalid/"}):
            with self.assertRaises(ValueError):
                ip_check.reader("https://backup.invalid/other")
            with patch(
                "ip_check.bounded",
                side_effect=lambda url, version: HOST if "backup" in url else "dns",
            ):
                self.assertEqual(ip_check.reader("https://main.invalid/")(), pair("dns", HOST))

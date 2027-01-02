"""Offline country policy and Telegram regression tests."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ip_check
import probe
from src.monitoring.engine import accept, valid, vpn_detail
from src.monitoring.ip_status import incident, ip_card, remember
from test_monitor import Backend, EXIT, HOST, NOW


class CountryTests(unittest.TestCase):
    def measure(self, country, via=EXIT, restored=HOST):
        backend = Backend()
        samples = iter([HOST, via, restored])
        requests = []

        def read(**kwargs):
            requests.append((backend.live, kwargs.get("country", False)))
            values = {"primary": next(samples)}
            if kwargs.get("country"):
                values["country"] = country
            return values

        with patch("probe.time.sleep"):
            result = probe.checked_result("XRAY", probe.NON_RU, read, backend, None)
        self.assertEqual(requests, [(False, False), (True, True), (False, False)])
        self.assertFalse(backend.live)
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, result)
            raw = (Path(tmp) / f"{NOW}.json").read_text()
            self.assertNotIn("192.0.2.", raw)
            self.assertNotIn(str(EXIT), raw)
            row = json.loads(raw)
            self.assertTrue(valid("XRAY", row))
            return row

    def test_strict_country_and_ip(self):
        fi = ip_check.Location(EXIT, "FI")
        self.assertEqual(self.measure(fi)["result"], "ok")
        self.assertTrue(self.measure(fi, via=HOST)["direct"])
        self.assertTrue(self.measure(ip_check.Location(HOST, "FI"))["direct"])
        self.assertEqual(self.measure(fi, restored=EXIT)["result"], "control")
        self.assertEqual(self.measure(fi, via="dns")["result"], "control")
        self.assertTrue(self.measure("dns", via=HOST)["direct"])

    def test_ru_unknown_and_recovery(self):
        ru = self.measure(ip_check.Location(EXIT, "RU"))
        self.assertEqual(ru["result"], "exit")
        ok = self.measure(ip_check.Location(EXIT, "DE"))
        unknown = self.measure("invalid")
        state = {}
        for i, row in enumerate([ru, ru, unknown, ok, ok]):
            accept(state, "XRAY", dict(row, at=NOW+i), 300)
            if i == 1:
                self.assertIn("Россия", vpn_detail({"XRAY": state}))
            self.assertEqual(bool(state.get("vpn")), i in (1, 2, 3))

    def test_country_unavailable(self):
        for error in ("dns_timeout", "invalid", "http_429", "tls", None):
            self.assertEqual(self.measure(error)["result"], "control")
        node = {"streams": {"XRAY": {}}}
        for i in range(2):
            accept(node["streams"]["XRAY"], "XRAY",
                   dict(self.measure("dns_timeout"), at=NOW+i), 300)
            remember(node, "XRAY")
        card = ip_card(node, incident(node), NOW+1, "lab", ["XRAY"])
        self.assertIn("Не удалось определить страну выхода", card)
        self.assertIn("DNS", card)
        self.assertIn("Ожидалось", card)
        self.assertIn("Внешний IP — изменился", card)
        self.assertIn("Страна выхода — не определена", card)
        self.assertNotIn("Выход через Россию", card)

    def test_observations(self):
        from src.monitoring.ip_status import COUNTRIES
        from src.monitoring.engine import text
        self.assertEqual(COUNTRIES, ip_check.COUNTRIES)
        ok = self.measure(ip_check.Location(EXIT, "FI"))
        data = ok["non_ru"]
        for code in ("ZZ", "ru", "<a>", ["RU"], None, "RU"):
            self.assertFalse(valid("XRAY", ok | {"non_ru": data | {"country": code}}))
        self.assertFalse(valid("HTTPS", ok))
        self.assertFalse(valid("XRAY", ok | {"non_ru": data | {"extra": "secret"}}))
        rows = [self.measure(ip_check.Location(EXIT, "RU")), self.measure(ip_check.Location(EXIT, "DE"))]
        states = {"XRAY": {}, "OUTLINE": {}}
        for i in range(2):
            for key, row in zip(states, rows):
                accept(states[key], key, dict(row, at=NOW+i), 300)
        msg = text("lab", "vpn", vpn_detail(states), NOW+1, states)
        self.assertIn("Россия (RU)", msg)
        self.assertIn("Ожидалось", msg)
        for i in range(2, 4):
            accept(states["XRAY"], "XRAY", dict(ok, at=NOW+i), 300)
        msg = text("lab", "vpn", "", NOW+3, states)
        self.assertIn("DE, FI", msg)
        self.assertNotIn("Россия", msg)
        self.assertIn("исходный IP восстановился", msg)

    def test_shared_dns_and_recovery(self):
        node = {"streams": {"XRAY": {}}}
        state = node["streams"]["XRAY"]
        row = dict(self.measure("dns", via="dns"), timing=[100, 3000, 1], dns_retry_ms=0)
        row["issues"]["backup"] = ["vpn", "dns_timeout"]
        self.assertTrue(valid("XRAY", row))
        for i in range(2):
            accept(state, "XRAY", dict(row, at=NOW+i), 300)
            remember(node, "XRAY")
        msg = incident(node)
        self.assertIn("всех трёх", msg)
        self.assertIn("Повторная проверка не помогла", msg)
        self.assertNotIn("Внешний IP — изменился", msg)
        ok = self.measure(ip_check.Location(EXIT, "FI"))
        for i in range(2, 4):
            accept(state, "XRAY", dict(ok, at=NOW+i), 300)
            remember(node, "XRAY")
        from src.monitoring.observer import observe
        with tempfile.TemporaryDirectory() as tmp:
            observe(node, {"XRAY": 120}, Path(tmp), NOW+3)
        self.assertNotIn("control", node["current"])
        msg = ip_card(node, node["current"].get("control", ""), NOW+3, "lab", ["XRAY"])
        self.assertIn("Страна выхода — FI", msg)
        self.assertIn("исходный IP восстановился", msg)
        self.assertNotIn("DNS", msg)

    def test_parse_location(self):
        for warp in ("on", "off"):
            body = f"ip={EXIT}\nloc=FI\nwarp={warp}\n".encode()
            line = ip_check.parse_location(body).encode()
            child = subprocess.CompletedProcess([], 0, line)
            with patch("subprocess.run", return_value=child):
                self.assertEqual(ip_check.bounded(ip_check.COUNTRY_URL), ip_check.Location(EXIT, "FI"))
        for bad in (b"ZZ", b"XX", b"T1", b"", b"FI\nloc=RU", b"ru", b"RU\nip=192.0.2.1"):
            with self.assertRaises(ValueError):
                ip_check.parse_location(b"ip=192.0.2.2\nloc=" + bad)

    def test_optional_location_target(self):
        with patch.dict("os.environ", CONTROL_BACKUP_URL=""), patch.object(
            ip_check, "bounded", return_value=HOST
        ) as fetch:
            read = ip_check.reader("https://example.org")
            self.assertEqual(set(read()), {"primary"})
            self.assertEqual(set(read(country=True)), {"primary", "country"})
            fetch.assert_any_call(ip_check.COUNTRY_URL, 4)
            self.assertEqual(fetch.call_count, 3)

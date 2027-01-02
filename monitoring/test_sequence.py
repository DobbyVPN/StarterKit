"""Six synthetic profiles. No network, Telegram or credentials."""

import json
import re
import tempfile
import unittest
from ipaddress import ip_address
from pathlib import Path

import probe
import sequence
from src.monitoring.observer import Plan, tick
from test_monitor import HOST, NOW, ROUTE
from test_selection import Shared

EXAMPLE = Path(__file__).with_name("sequence.example.json")


class SequenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "inbox" / "lab"
        self.jobs = sequence.load(EXAMPLE)
        self.profiles = []
        self.exits = []
        for name, (protocol, expected, pin) in self.jobs.items():
            (self.out / name).mkdir(parents=True)
            self.profiles.append(
                dict(index=int(pin[0]), protocol=protocol, description=pin[2])
            )
            self.exits.append(ip_address(expected))
        self.backend = Shared(self.profiles)
        self.failed = None

    def read(self):
        if not self.backend.live:
            return HOST
        if self.backend.index == self.failed:
            return HOST
        return self.exits[self.backend.index]

    def cycle(self, at=NOW):
        return sequence.cycle(self.jobs, self.out, self.read, self.backend, lambda: at)

    def test_dynamic_sequence(self):
        data = json.loads(EXAMPLE.read_text())
        for row in data["profiles"]:
            row["exit"] = "dynamic"
        path = self.root / "dynamic.json"
        path.write_text(json.dumps(data))
        jobs = sequence.load(path)
        self.assertTrue(sequence.cycle(jobs, self.out, {4: self.read}, self.backend, lambda: NOW))
        for name in jobs:
            report = json.loads((self.out / name / f"{NOW}.json").read_text())
            self.assertEqual(report, {"at": NOW, "result": "ok", "cycle": NOW})

    def test_order_and_cleanup(self):
        self.assertTrue(self.cycle())
        actions = [c[0] for c in self.backend.calls if c[0] in ("start", "stop")]
        self.assertEqual(actions, ["start", "stop"] * 6)
        self.assertEqual(
            [c[2] for c in self.backend.calls if c[0] == "start"], list("012345")
        )
        for name in self.jobs:
            self.assertEqual(
                json.loads((self.out / name / f"{NOW}.json").read_text()),
                {"at": NOW, "result": "ok", "cycle": NOW},
            )

    def test_cleanup_failure_stops_and_restart_advances(self):
        self.backend.stuck = True
        self.assertFalse(self.cycle())
        self.assertEqual(len(list(self.out.glob("*/*.json"))), 1)
        self.backend = Shared(self.profiles)
        self.assertTrue(self.cycle(NOW + 120))
        self.assertEqual(next(c[2] for c in self.backend.calls if c[0] == "start"), "1")

    def test_unconfirmed_direct_exit_stops_cycle(self):
        read = iter([HOST, self.exits[0], self.exits[0]]).__next__
        self.assertFalse(sequence.cycle(self.jobs, self.out, read, self.backend))
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 1)

    def test_clean_runtime_failure_keeps_container(self):
        def fail_first(action, *args):
            result = self.backend(action, *args)
            if action == "start" and self.backend.index == 0:
                raise probe.RuntimeFailed
            return result

        self.assertTrue(sequence.cycle(self.jobs, self.out, self.read, fail_first))
        first = next((self.out / "OUTLINE.a").glob("*.json"))
        self.assertEqual(json.loads(first.read_text())["result"], "checker")
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 6)
        self.assertFalse(self.backend.live)

    def test_six_runtime_failures_one_container(self):
        self.backend.fail = probe.RuntimeFailed()
        self.assertTrue(self.cycle())
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 6)
        files = list(self.out.glob("*/*.json"))
        self.assertEqual(len(files), 6)
        self.assertTrue(all(json.loads(p.read_text())["result"] == "checker" for p in files))

    def test_recovering_backend_cannot_be_reused(self):
        self.backend.fail = probe.RuntimeFailed()

        def recovery(action, *args):
            result = self.backend(action, *args)
            if action == "snapshot" and not self.backend.live:
                result["recovering"] = True
            return result

        self.assertFalse(sequence.cycle(self.jobs, self.out, self.read, recovery))
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 1)

    def test_unclean_runtime_failure_stops(self):
        self.backend.fail = probe.RuntimeFailed()
        self.backend.stuck = True
        self.assertFalse(self.cycle())
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 1)

    def test_changed_exit_after_runtime_failure_stops(self):
        self.backend.fail = probe.RuntimeFailed()
        read = iter([HOST, self.exits[0]]).__next__
        self.assertFalse(sequence.cycle(self.jobs, self.out, read, self.backend))
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), 1)

    def test_inventory_mismatch_blocks_all(self):
        self.profiles[-1]["description"] = "changed"
        self.assertTrue(self.cycle())
        self.assertFalse(any(c[0] == "start" for c in self.backend.calls))
        self.assertTrue(
            all(
                json.loads(p.read_text())["result"] == "selection"
                for p in self.out.glob("*/*.json")
            )
        )

    def test_invalid_streams(self):
        for bad in ["../bad", "OUTLINE.b", "XRAY.", "UNKNOWN.a"]:
            data = json.loads(EXAMPLE.read_text())
            data["profiles"][0]["stream"] = bad
            path = self.root / "invalid.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                sequence.load(path)

    async def test_grouped_incident_and_five_clean_cycles(self):
        spec = dict(roles=["vpn-path"], streams=dict.fromkeys(self.jobs, 120))
        plan = Plan.load(ROUTE | {"nodes": {"lab": spec}}, 10, 20)
        events = []

        async def send(chat, topic, body, mid):
            events.append((body, mid))
            return mid or 42

        # Synthetic 49 failed observations across six streams, then 30 successes.
        for cycle in range(14):
            at = NOW + 120 * cycle
            for i, key in enumerate(self.jobs):
                if cycle == 8 and i:
                    continue
                if cycle < 9:
                    failed = {"primary": "dns_timeout", "backup": "http_503"}
                    row = probe.checked_result("XRAY", str(self.exits[0]), lambda: failed,
                                               self.backend, None)
                else:
                    row = "ok"
                probe.emit(self.out / key, at, row)
            await tick(plan, self.out.parent, self.root, at + 10, send)
        self.assertEqual(sum(mid is None for _, mid in events), 2)
        self.assertEqual(events[0][0].count("DNS"), 1)
        from src.core.branding import personalize
        cards = [re.sub(r"<[^>]*>", "", personalize(body)) for body, _ in events]
        self.assertNotIn("[[icon:", "".join(cards))
        self.assertIn("⚠️ Не удалось проверить внешний IP", cards[0])
        self.assertIn("🔍 До подключения к VPN", cards[0])
        self.assertIn("⚠️ Не удалось проверить внешний IP", cards[-2])
        self.assertIn("✅ Проверка внешнего IP восстановлена", cards[-1])
        self.assertNotIn("Узел", "".join(cards))
        self.assertNotIn("Начало сбоя", cards[-1])
        self.assertIn("Начало сбоя — 📅 15.01.2027   🕓 11:00 МСК", cards[0])
        self.assertIn("Последняя проверка — 📅 15.01.2027   🕓 11:16 МСК", cards[-2])
        self.assertIn("Проверить внешний IP не удавалось 20 минут.", cards[-1])
        self.assertIn("Восстановлено — 📅 15.01.2027   🕓 11:20 МСК", cards[-1])
        self.assertNotIn("IP получен", str(events))
        self.assertIn("DNS", events[-2][0])
        self.assertIn("6 из 6", events[-1][0])
        self.assertNotIn("VPN работает", events[-1][0])
        self.assertNotIn(str(HOST), str(events))
        self.assertNotIn("Сбой подключения", str(events))

    def test_tunnel_observation_timeout_keeps_safe_sequence_running(self):
        def read():
            if self.backend.live:
                raise TimeoutError("sensitive exception")
            return HOST

        self.assertTrue(sequence.cycle(self.jobs, self.out, read, self.backend, lambda: NOW))
        for name in self.jobs:
            row = json.loads((self.out / name / f"{NOW}.json").read_text())
            self.assertEqual(row, {"result":"control", "at":NOW, "cycle":NOW, "issues":{"primary":["vpn","unknown"]}})

    async def test_one_exit_mismatch_and_recovery(self):
        spec = dict(roles=["vpn-path"], streams=dict.fromkeys(self.jobs, 120))
        plan = Plan.load(ROUTE | {"nodes": {"lab": spec}}, 10, 20)
        events = []

        async def send(chat, topic, body, mid):
            events.append((body, mid))
            return mid or 42

        for i in range(4):
            self.failed = 3 if i < 2 else None
            at = NOW + 120 * i
            self.assertTrue(self.cycle(at))
            result = await tick(plan, self.out.parent, self.root, at, send)
            self.assertEqual(result, 0)
        self.assertEqual([mid for _, mid in events], [None, None])
        self.assertIn("OUTLINE.d", events[0][0])
        self.assertNotIn("XRAY", events[0][0])
        self.assertIn("Работают 5 из 6 подключений", events[0][0])
        self.assertIn("<blockquote>", events[0][0])
        self.assertNotIn("Первая проверка прошла", str(events))
        self.assertIn("Все подключения работают — 6 из 6", events[-1][0])

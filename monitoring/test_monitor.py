"""Offline only. Run from repository root with PYTHONPATH=bot:monitoring."""

import json
import tempfile
import unittest
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import patch

import https_probe
import probe
from src.monitoring.engine import CT, accept, valid
from src.monitoring.observer import Plan, tick
from src.monitoring.route import authorized, fingerprint, owner_request

NOW = 1800000000
HOST = ip_address("192.0.2.1")
EXIT = ip_address("192.0.2.2")
PROFILE = {"index": 0, "protocol": "XRAY"}
ROUTE = {"owner": 10, "bot": 20, "chat": -1001234567890, "topic": 42}


class Backend:
    def __init__(self):
        self.live = False
        self.calls = []
        self.profile = PROFILE
        self.changes = {}
        self.fail = None
        self.stuck = False

    def __call__(self, action, *args):
        self.calls.append((action, *args))
        base = dict(session_id="test", generation=3, digest="config")
        if action == "configure":
            return dict(base, profiles=[self.profile])
        if action == "start":
            self.live = True
            if self.fail:
                raise self.fail
        if action == "stop" and not self.stuck:
            self.live = False
        if not self.live:
            return dict(base, state="CONFIGURED", vpn_active=False, cleanup_complete=True)
        return (
            dict(
                base,
                state="CONNECTED",
                active_mode="PROFILE_INDEX",
                active_digest="config",
                active_index=0,
                active_profile=PROFILE,
                recovering=False,
                vpn_active=True,
            )
            | self.changes
        )


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.call = Backend()

    def run_probe(self, *answers):
        it = iter(answers)

        def read():
            value = next(it)
            if value is None:
                raise TimeoutError
            return value

        return probe.check("XRAY", str(EXIT), read, self.call)

    def test_guarded_session(self):
        self.assertEqual(self.run_probe(HOST, EXIT, HOST), "ok")
        self.assertIn(
            ("start", "--profile", "0", "--session-id", "test", "--config-digest", "config"),
            self.call.calls,
        )
        self.assertIn(("stop", "--session-id", "test", "--generation", "3"), self.call.calls)
        self.assertFalse(self.call.live)

    def test_no_direct_exit(self):
        self.assertEqual(self.run_probe(HOST, HOST, HOST), "exit")
        self.assertEqual(self.run_probe(EXIT), "checker")

    def test_bad_inventory(self):
        self.call.profile = dict(PROFILE, protocol="OUTLINE")
        self.assertEqual(self.run_probe(HOST), "selection")
        self.assertFalse(any(c[0] == "start" for c in self.call.calls))

    def test_wrong_active_profile(self):
        for changed in (
            {"active_index": 1},
            {"recovering": True},
            {"vpn_active": False},
            {"active_digest": "other"},
            {"active_mode": "AUTO_SELECT"},
        ):
            self.call.changes = changed
            self.assertEqual(self.run_probe(HOST), "checker")
            self.assertFalse(self.call.live)

    def test_control_brackets_tunnel(self):
        self.assertEqual(self.run_probe(None), "control")
        self.assertEqual(self.run_probe(HOST, None, None), "control")
        self.assertEqual(self.run_probe(HOST, None, HOST), "control")
        self.assertFalse(self.call.live)

    def test_cleanup_failure_overrides_success(self):
        self.call.stuck = True
        self.assertEqual(self.run_probe(HOST, EXIT, HOST), "checker")

    def test_probe_vs_platform_error(self):
        self.call.fail = probe.TunnelFailed
        self.assertEqual(self.run_probe(HOST, HOST), "down")
        self.call.fail = TimeoutError
        self.assertEqual(self.run_probe(HOST), "checker")
        self.assertFalse(self.call.live)

    def test_cli_envelope(self):
        with patch("probe.subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = b'{"ok":false,"error":{"code":"PROBE_FAILED"}}'
            with self.assertRaises(probe.TunnelFailed):
                probe.cli("start")
            with self.assertRaises(probe.Fault):
                probe.cli("configure")
            run.return_value.stdout = b'{"ok":false,"error":{"code":"PLATFORM_FAILED"}}'
            with self.assertRaises(probe.Fault):
                probe.cli("start")

    def test_minimal_output(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            probe.emit(folder, NOW - 86401, "ok")
            probe.emit(folder, NOW, "checker")
            self.assertEqual(
                [json.loads(f.read_text()) for f in folder.iterdir()],
                [{"at": NOW, "result": "checker"}],
            )


def ct(at, used=70, failures=0, overflows=0, boot="a" * 16):
    return dict(at=at, used=used, limit=100, failures=failures, overflows=overflows, boot=boot)


class RouteTests(unittest.TestCase):
    def test_no_defaults(self):
        for bad in (
            dict(topic=1),
            dict(topic=0),
            dict(chat=1),
            dict(owner=11),
            dict(bot=11),
            dict(topic=True),
            dict(topic="10"),
            dict(chat=None),
            dict(extra=1),
        ):
            with self.assertRaises(ValueError):
                Plan.load(
                    ROUTE | {"nodes": {"vpn": {"roles": ["vpn"], "streams": {"XRAY": 30}}}} | bad,
                    10,
                    20,
                )

    def test_approval_scope(self):
        raw = ROUTE | {"nodes": {"vpn": {"roles": ["vpn"], "streams": {"XRAY": 30}}}}
        plan = Plan.load(raw, 10, 20)
        self.assertTrue(authorized(plan, fingerprint(plan).decode()))
        self.assertFalse(authorized(plan, None))
        self.assertFalse(authorized(Plan.load(raw | {"topic": 99}, 10, 20), fingerprint(plan)))
        self.assertTrue(owner_request(10, 10, 10, True, True))
        for args in [
            (10, 10, 10, False, True),
            (10, 11, 11, True, True),
            (10, 10, 10, True, False),
        ]:
            self.assertFalse(owner_request(*args))

    def test_schema(self):
        for change in (dict(ip="private"), dict(used=None), dict(limit=0), dict(boot="bad")):
            self.assertFalse(valid(CT, ct(NOW) | change))
        self.assertFalse(valid("XRAY", {"at": NOW, "result": "token"}))
        self.assertFalse(valid("XRAY", {"at": NOW, "result": "ok", "url": "secret"}))

    def test_ct_thresholds(self):
        s = {}
        for sec, pct in [(0, 80), (10, 90), (20, 91)]:
            accept(s, CT, ct(NOW + sec, pct), 40)
            self.assertTrue(s["warning"])
            self.assertFalse(s.get(CT))
        accept(s, CT, ct(NOW + 30, 94), 40)
        self.assertTrue(s[CT])
        for t in range(40, 151, 10):
            accept(s, CT, ct(NOW + t, failures=int(t >= 90)), 40)
            self.assertTrue(s[CT])
        accept(s, CT, ct(NOW + 160, failures=1), 40)
        self.assertFalse(s[CT])

    def test_ct_reboot_gap_and_reset(self):
        s = {}
        accept(s, CT, ct(NOW, 98), 40)
        accept(s, CT, ct(NOW + 30, 97), 40)
        self.assertFalse(s.get(CT))
        accept(s, CT, ct(NOW + 40, 94, overflows=6, boot="b" * 16), 40)
        self.assertFalse(s.get(CT))
        accept(s, CT, ct(NOW + 50, 70, overflows=7, boot="b" * 16), 40)
        self.assertTrue(s[CT])


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)
        self.inbox = self.store / "in"
        self.events = []
        self.delivery_failed = False
        self.setup_plan({"XRAY": 30})

    def setup_plan(self, sources):
        self.plan = Plan.load(
            ROUTE | {"nodes": {"vpn-a": {"roles": ["edge"], "streams": sources}}}, 10, 20
        )

    async def publish(self, chat, topic, body, mid):
        self.assertEqual((chat, topic), (ROUTE["chat"], 42))
        if self.delivery_failed:
            raise TimeoutError
        self.events.append((body, mid))
        return mid or len(self.events)

    async def step(self, t, **samples):
        for key, value in samples.items():
            folder = self.inbox / "vpn-a" / key
            folder.mkdir(parents=True, exist_ok=True)
            data = value if isinstance(value, dict) else {"at": NOW + t, "result": value}
            (folder / f"{NOW + t}.json").write_text(json.dumps(data))
        return await tick(self.plan, self.inbox, self.store, NOW + t, self.publish)

    async def test_migration_reposts_active_incident_once_without_old_message_id(self):
        await self.step(0, XRAY="down")
        await self.step(30, XRAY="down")
        self.assertEqual(len(self.events), 1)
        self.events.clear()
        for t in (31, 32):
            await tick(self.plan, self.inbox, self.store, NOW+t, self.publish,
                       session="new", delivery_chat=-1001234567899)
        self.assertEqual(len(self.events), 2)
        self.assertIn("Мониторинг подключён", self.events[0][0])
        self.assertIn("Сбой подключения", self.events[1][0])
        self.assertIsNone(self.events[1][1])

    async def test_connection_notice_before_incident_and_after_reactivation(self):
        await self.step(0, XRAY="down")
        (self.inbox / "vpn-a" / "XRAY" / f"{NOW+30}.json").write_text(
            json.dumps({"at": NOW+30, "result": "down"})
        )
        for session in ("one", "one", "two"):
            await tick(self.plan, self.inbox, self.store, NOW+30, self.publish, session=session)
        self.assertEqual(len(self.events), 3)
        self.assertIn("Мониторинг подключён", self.events[0][0])
        self.assertIn("0 из 1", self.events[0][0])
        self.assertIn("Сбой подключения", self.events[1][0])
        self.assertEqual(self.events[2], self.events[0])

    async def test_connection_retry_and_six_profiles(self):
        sources = {f"XRAY.{key}": 30 for key in "abcdef"}
        self.setup_plan(sources)
        await self.step(0, **dict.fromkeys(sources, "ok"))
        for fail in (True, False, False):
            self.delivery_failed = fail
            errors = await tick(self.plan, self.inbox, self.store, NOW, self.publish, session="one")
            self.assertEqual(errors, int(fail))
        self.assertEqual(len(self.events), 1)
        self.assertIn("6 из 6", self.events[0][0])

    async def test_single_profile_cards(self):
        self.setup_plan({"XRAY.a": 30})
        for i, status in enumerate(["down", "down", "ok", "ok"]):
            await self.step(30 * i, **{"XRAY.a": status})
        self.assertEqual([mid for _, mid in self.events], [None, None])
        for (body, _), role in zip(self.events, ("status_warn", "shield")):
            self.assertTrue(body.startswith("<b>[[icon:" + role))
            self.assertIn("vpn-a (Xray)", body)
            self.assertNotIn("edge", body)
            self.assertNotIn("XRAY.a", body)
            self.assertNotIn("·", body)
            self.assertRegex(body, r"📅\]\] <i>\d\d\.\d\d\.\d{4}</i> +\[\[icon:clock\|🕓\]\] <i>\d\d:\d\d МСК</i>$")

    async def test_selection_incident(self):
        self.assertFalse(valid("HTTPS", {"at": NOW, "result": "selection"}))
        for t in (0, 30, 60):
            await self.step(t, XRAY="selection")
        self.assertEqual(len(self.events), 1)
        self.assertIn("Проверьте подписку мониторинга", self.events[0][0])
        self.assertNotIn("VPN", self.events[0][0])
        await self.step(90, XRAY="ok")
        await self.step(120, XRAY="ok")
        self.assertEqual(len(self.events), 2)
        self.assertIn("снова доступен", self.events[-1][0])

    async def test_selection_does_not_close_outage(self):
        for t in (0, 30):
            await self.step(t, XRAY="down")
        for t in (60, 90, 120):
            await self.step(t, XRAY="selection")
        self.assertIn("Статус VPN пока неизвестен", self.events[1][0])
        self.assertFalse(any("восстановлено" in msg for msg, _ in self.events))

    async def test_persistence_and_protocol_grouping(self):
        self.setup_plan({"XRAY": 30, "OUTLINE": 30})
        await self.step(0, XRAY="down", OUTLINE="ok")
        await self.step(0)
        self.assertEqual(self.events, [])
        await self.step(30, XRAY="down", OUTLINE="down")
        await self.step(60, XRAY="down", OUTLINE="down")
        await self.step(90, XRAY="down", OUTLINE="down")
        self.assertEqual([e[1] for e in self.events], [None, None])
        self.assertIn("OUTLINE", self.events[-1][0])
        await self.step(120, XRAY="ok", OUTLINE="ok")
        await self.step(150, XRAY="ok", OUTLINE="ok")
        self.assertEqual(sum(mid is None for _, mid in self.events), 3)
        self.assertIn("Две проверки подряд прошли успешно.", self.events[-1][0])

    async def test_exit_mismatch_duration_does_not_claim_downtime(self):
        names = [f"XRAY.{c}" for c in "abcdef"]
        self.setup_plan(dict.fromkeys(names, 120))
        for t in (0, 120):
            await self.step(t, **dict.fromkeys(names, "exit"))
        elapsed = (8 * 60 + 8) * 60
        for t in (elapsed - 120, elapsed):
            await self.step(t, **dict.fromkeys(names, "ok"))
        card, mid = self.events[-1]
        self.assertIsNone(mid)
        self.assertIn("Все подключения работают — 6 из 6", card)
        self.assertIn("Мониторинг не мог подтвердить работу VPN 8 ч 8 мин.", card)
        self.assertNotIn("Сбой длился", card)
        self.assertNotIn("Подключение восстановлено", card)

    async def test_control_history_survives_partial_recovery_and_delayed_delivery(self):
        names = [f"XRAY.{c}" for c in "abcdef"]
        self.setup_plan(dict.fromkeys(names, 30))
        def failure(t):
            return dict(at=NOW + t, result="control",
                        issues={"primary": ["vpn","dns_timeout"], "backup": ["vpn","http_503"]})
        for t in (0, 30):
            await self.step(t, **dict.fromkeys(names, failure(t)))
        await self.step(60, **{names[0]: "ok"})
        await self.step(90, **{names[0]: "ok"})
        self.assertEqual(self.events[-1][1], 1)
        self.assertIn("Затронутые профили</b>\nXRAY.a", self.events[-1][0])
        self.assertIn("через VPN", self.events[-1][0])
        self.assertIn("HTTP 503", self.events[-1][0])
        self.assertIn("DNS", self.events[-1][0])
        for t in (100, 120):
            await self.step(t, **dict.fromkeys(names[1:], "exit"))
        recovery, = [body for body, _ in self.events if "Проверка внешнего IP восстановлена" in body]
        self.assertIn("6 из 6", recovery)
        self.assertIn("Проверить внешний IP не удавалось 2 минуты.", recovery)
        self.assertIn("11:02 МСК", recovery)
        self.assertFalse(any("Все подключения работают" in body for body, _ in self.events))
        self.assertNotIn("VPN прошёл", recovery)

    async def test_country_warning_survives_staggered_success(self):
        names = ["XRAY.a", "XRAY.b", "OUTLINE.a", "OUTLINE.b", "OUTLINE.c", "OUTLINE.d"]
        self.setup_plan(dict.fromkeys(names, 120))
        for i, failed in enumerate([["XRAY.b"], names[:2], ["XRAY.b"], [], []]):
            t = i * 120
            samples = dict.fromkeys(names, "ok")
            for key in failed:
                samples[key] = {"at": NOW+t, "result": "control",
                                "issues": {"country": ["vpn", "dns"]}}
            await self.step(t, **samples)
            if i == 2:
                warnings = list(self.events)
            if i == 3:
                self.assertEqual(self.events, warnings)
        self.assertEqual(sum(mid is None for _, mid in self.events), 2)
        for body, _ in self.events[:-1]:
            self.assertIn("Не удалось определить страну выхода", body)
            self.assertIn("DNS", body)
            self.assertNotIn("Ждём вторую", body)
        body, mid = self.events[-1]
        self.assertIsNone(mid)
        self.assertIn("Проверка страны выхода восстановлена", body)
        self.assertIn("6 из 6", body)
        self.assertIn("8 минут", body)

    async def test_retry_original_warning_during_first_success(self):
        await self.step(0, XRAY="down")
        self.delivery_failed = True
        await self.step(30, XRAY="down")
        self.delivery_failed = False
        await self.step(60, XRAY="ok")
        self.assertIn("Сбой подключения к VPN", self.events[0][0])
        await self.step(90, XRAY="down")
        await self.step(120, XRAY="ok")
        self.assertEqual(len(self.events), 1)
        await self.step(150, XRAY="ok")
        self.assertEqual([mid for _, mid in self.events], [None, None])

    async def test_four_dns_failures_six_unexpected_addresses(self):
        names = [f"XRAY.{c}" for c in "abcdef"]
        self.setup_plan(dict.fromkeys(names, 30) | {"HTTPS": 30})
        for t in (0, 30, 60, 90):
            samples = dict.fromkeys(names, "exit")
            if t < 60:
                samples.update(dict.fromkeys(names[:4], {
                    "at": NOW + t, "result": "control",
                    "issues": {"primary": ["vpn","dns"], "backup": ["vpn","dns"]},
                }))
            await self.step(t, HTTPS="ok", **samples)
        recovery, = [body for body, _ in self.events if "Проверка внешнего IP восстановлена" in body]
        self.assertIn("6 из 6", recovery)
        self.assertIn("ошибок DNS нет", recovery)
        self.assertIn("vpn-a", recovery)
        self.assertNotIn("VPN", recovery)
        node = json.loads((self.store / "monitor.json").read_text())["nodes"]["vpn-a"]
        self.assertIn("vpn", node["sent"])
        self.assertNotIn("control", node["sent"])

    async def test_fallback_dns_error_suppresses_dns_all_clear(self):
        for t in (0,30,60,90):
            await self.step(t, XRAY={"at":NOW+t,"result":"control" if t<60 else "ok",
                                     "issues":{"primary":["vpn","dns_timeout"]}})
        self.assertIn("Проверка внешнего IP восстановлена",self.events[-1][0])
        self.assertNotIn("ошибок DNS нет",self.events[-1][0])

    async def test_partial_ip_recovery_does_not_imply_all_addresses_known(self):
        self.setup_plan({"XRAY.a":30,"XRAY.b":30,"XRAY.c":30})
        for t in (0,30,60,90):
            await self.step(t, **{
                "XRAY.a": {"at":NOW+t,"result":"control" if t<60 else "ok",
                           "issues":{"primary":["vpn","dns"]}},
                "XRAY.b":"down", "XRAY.c":"ok",
            })
        card, = [body for body, _ in self.events if "Проверка внешнего IP восстановлена" in body]
        self.assertIn("2 из 3",card)
        self.assertNotIn("ошибок DNS нет",card)
        self.assertNotIn("для всех",card)

    async def test_unknown_does_not_close_or_trigger_vpn_alarm(self):
        for t in (0, 30):
            await self.step(t, XRAY="control")
        self.assertIn("Этап и причина неизвестны", self.events[0][0])
        for t, result in [(60,"ok"), (90,"checker"), (120,"ok")]:
            await self.step(t, XRAY=result)
        self.assertFalse(any("Восстановлено —" in body for body, _ in self.events))
        await self.step(150, XRAY="ok")
        self.assertIn("Проверка внешнего IP восстановлена", self.events[-1][0])

    async def test_fallback_is_not_an_outage(self):
        for t in (0, 30):
            await self.step(t, XRAY=dict(at=NOW+t, result="ok", issues={"primary":["vpn","tcp"]}))
        self.assertEqual(self.events, [])

    async def test_delayed_edit_uses_measurement_time_and_survives_retry(self):
        await self.step(0, XRAY="control")
        await self.step(60, XRAY="control")
        self.delivery_failed = True
        await self.step(120, XRAY="control")
        self.delivery_failed = False
        await self.step(180)
        body, mid = self.events[-1]
        self.assertEqual(mid, 1)
        self.assertIn("11:02 МСК", body)
        self.assertNotIn("11:03 МСК", body)
        await self.step(190)
        self.assertEqual(len(self.events), 2)

    async def test_no_control_recovery_on_failed_start_or_missing_feed(self):
        for i, result in enumerate(["control", "control", "down", "down"]):
            await self.step(30*i, XRAY=result)
        await self.step(300)
        self.assertFalse(any("Восстановлено —" in body for body, _ in self.events))

    async def test_no_false_vpn_recovery(self):
        await self.step(0, XRAY="down")
        await self.step(30, XRAY="down")
        await self.step(60, XRAY="control")
        await self.step(90, XRAY="control")
        await self.step(300)
        self.assertEqual(sum(mid is None for _, mid in self.events), 3)
        self.assertFalse(any("восстановлено" in e[0] for e in self.events))

    async def test_heartbeat_and_replay(self):
        await self.step(0)
        await self.step(151, XRAY={"at": NOW, "result": "ok"})
        await self.step(180)
        self.assertEqual(len(self.events), 1)
        self.assertIn("Нет свежих результатов проверки", self.events[0][0])
        await self.step(190, XRAY="ok")
        await self.step(220, XRAY="ok")
        self.assertIn("снова получает результаты", self.events[-1][0])

    async def test_failed_delivery_and_unapproved_change(self):
        self.delivery_failed = True
        await self.step(0, XRAY="down")
        self.assertEqual(await self.step(30, XRAY="down"), 1)
        self.delivery_failed = False
        await self.step(60)
        self.assertEqual(len(self.events), 1)
        self.plan = Plan.load(ROUTE | {"nodes": self.plan.nodes, "topic": 101}, 10, 20)
        with self.assertRaises(ValueError):
            await self.step(90, XRAY="ok")
        self.assertEqual(len(self.events), 1)

    async def test_independent_ct_and_vpn(self):
        self.setup_plan({"XRAY": 30, CT: 10})
        await self.step(0, XRAY="down", conntrack=ct(NOW))
        await self.step(10, conntrack=ct(NOW + 10, overflows=1))
        self.assertIn("переполнение", self.events[0][0])
        await self.step(30, XRAY="down", conntrack=ct(NOW + 30, overflows=1))
        for t in range(40, 100, 10):
            await self.step(t, conntrack=ct(NOW + t, overflows=1))
        self.assertEqual(len(self.events), 3)
        self.assertIn("Conntrack", self.events[-1][0])
        self.assertIn("восстановлено", self.events[-1][0])
        await self.step(135)
        self.assertIn("Доставка метрик", self.events[-1][0])

    async def test_roles_and_missing_values(self):
        self.setup_plan(
            {
                "cpu": {"period": 10, "high": 90, "low": 70},
                "service.web": {"period": 10},
                "node": {"period": 10},
            }
        )
        for t in (0, 10, 20, 30, 40, 50):
            values = {
                "node": 1,
                "service.web": 0 if t < 40 else 1,
                "cpu": 96 if t < 20 else None if t < 40 else 0,
            }
            await self.step(t, **{k: dict(at=NOW + t, value=v) for k, v in values.items()})
            if t == 30:
                self.assertEqual(len(self.events), 3)
                self.assertIn("нет свежих данных", self.events[-1][0])
        self.assertEqual(len(self.events), 6)
        self.assertTrue(all("vpn-a" in body for body, _ in self.events))
        self.assertFalse(any("Доступность узла" in body for body, _ in self.events))

    async def test_mixed_nodes_and_untrusted_input(self):
        example = json.loads(Path(__file__).with_name("route.example.json").read_text())
        self.plan = Plan.load(example | ROUTE, 10, 20)
        await self.step(0)
        await self.step(400)
        self.assertTrue(any("edge-a" in body for body, _ in self.events))
        self.assertTrue(any("node-b" in body for body, _ in self.events))
        self.assertFalse(any(" — VPN — " in body for body, _ in self.events))
        for bad in ["../edge", "service.10.0.0.1", "unknown", "service.my secret"]:
            with self.assertRaises(ValueError):
                self.setup_plan({bad: {"period": 10}})
        for stream in ("cpu", "memory", "disk.root", "rx_bps", "tx_bps", "errors", "loss_bp"):
            self.assertTrue(valid(stream, {"at": NOW, "value": 0}))
            self.assertFalse(valid(stream, {"at": NOW, "value": -1}))
        self.assertFalse(valid("loss_bp", {"at": NOW, "value": 10001}))

    async def test_delayed_batch_and_missing_feed(self):
        self.setup_plan({"cpu": {"period": 10, "high": 90, "low": 70}})
        folder = self.inbox / "vpn-a" / "cpu"
        folder.mkdir(parents=True)
        for t in range(0, 60, 10):
            (folder / f"{NOW + t}.json").write_text(
                json.dumps(dict(at=NOW + t, value=98 if t < 20 else 30))
            )
        await self.step(60)
        self.assertIn("98%", self.events[0][0])
        await self.step(70)
        self.assertIn("восстановлено", self.events[1][0])

    async def test_repeated_peak_updates_same_message(self):
        self.setup_plan({"memory": {"period": 10, "high": 90, "low": 70}})
        for t, v in enumerate([90, 91, 92, 89, 85, 80, 70, 69]):
            await self.step(t * 10, memory={"at": NOW + t * 10, "value": v})
        self.assertEqual([e[1] for e in self.events], [None, 1, None])
        self.assertIn("92%", self.events[1][0])

    async def test_vpn_lost_and_recovered_in_batch(self):
        folder = self.inbox / "vpn-a" / "XRAY"
        folder.mkdir(parents=True)
        for t, result in [(0, "down"), (30, "down"), (60, "ok"), (90, "ok")]:
            probe.emit(folder, NOW + t, result)
        await self.step(100)
        self.assertEqual(len(self.events), 1)
        self.assertIn("Сбой подключения к VPN", self.events[0][0])
        await self.step(120)
        self.assertIn("Работа VPN подтверждена", self.events[1][0])

    async def test_malformed_old_future_and_symlinks(self):
        folder = self.inbox / "vpn-a" / "XRAY"
        folder.mkdir(parents=True)
        await self.step(0)
        (folder / f"{NOW + 100}.json").write_text("bad")
        (folder / f"{NOW + 102}.json").write_bytes(b"x" * 520)
        (folder / f"{NOW + 104}.json").symlink_to(self.store / "monitor.json")
        probe.emit(folder, NOW + 999, "ok")
        await self.step(151)
        self.assertEqual(len(self.events), 1)
        self.assertIn("нет данных", self.events[0][0])

    async def test_same_transport_multiple_profiles(self):
        self.setup_plan({"XRAY.a": 30, "XRAY.b": 30})
        for i in [0, 30]:
            await self.step(i, **{"XRAY.a": "down", "XRAY.b": "ok"})
        self.assertIn("Недоступен профиль — XRAY.a", self.events[0][0])
        self.assertNotIn("Отдельной проверки узла нет", self.events[0][0])
        for i in [60, 90, 120]:
            await self.step(i, **{"XRAY.a": "down", "XRAY.b": "down"})
        self.assertEqual(len(self.events), 2)
        self.assertIn("все проверенные подключения", self.events[-1][0])
        self.assertIsNone(self.events[-1][1])
        await self.step(150, **{"XRAY.a": "control", "XRAY.b": "down"})
        self.assertNotIn("все проверенные", self.events[-1][0])
        self.assertIn("Нет подтверждения — XRAY.a", self.events[-1][0])

    async def test_service_recovery_is_not_vpn_recovery(self):
        self.setup_plan({"HTTPS": 15, "OUTLINE": 30})
        await self.step(0, HTTPS="down", OUTLINE="down")
        await self.step(15, HTTPS="down")
        await self.step(30, HTTPS="ok", OUTLINE="down")
        await self.step(45, HTTPS="ok")
        self.assertIn("HTTPS", self.events[-1][0])
        self.assertIn("восстановлено", self.events[-1][0])
        self.assertFalse(any("VPN" in msg and "восстановлено" in msg for msg, _ in self.events))
        self.assertFalse(any("все проверенные" in msg for msg, _ in self.events))

    async def test_control_is_not_a_service_failure(self):
        self.setup_plan({"HTTPS": 15, "XRAY.a": 30, "XRAY.b": 30})
        for t in (0, 30):
            await self.step(t, **{"HTTPS": "control", "XRAY.a": "exit", "XRAY.b": "checker"})
        self.assertTrue(any("Внешний IP отличается от ожидаемого" in msg for msg, _ in self.events))
        self.assertFalse(
            any("Сервис недоступен" in msg or "все проверенные" in msg for msg, _ in self.events)
        )

    async def test_partial_recovery_and_retry(self):
        self.setup_plan({"XRAY.a": 30, "XRAY.b": 30})
        with patch.dict("os.environ", {"DOBBY_MONITOR_LABELS": '{"XRAY.b":"VLESS <gRPC>"}'}):
            for i, status in enumerate(["down", "down", "ok", "ok"]):
                await self.step(30*i, **{"XRAY.a":status, "XRAY.b":"down"})
            self.assertIn("VPN частично восстановлен", self.events[-1][0])
            self.assertIn("VLESS &lt;gRPC&gt;", self.events[-1][0])
            self.assertEqual(self.events[-1][1], 1)
            await self.step(120, **{"XRAY.a":"ok","XRAY.b":"ok"})
            self.delivery_failed = True
            self.assertEqual(await self.step(150, **{"XRAY.a":"ok","XRAY.b":"ok"}),1)
            self.delivery_failed = False
            await self.step(155)
            await self.step(160)
            self.assertIn("Все подключения работают", self.events[-1][0])
            self.assertIn("Мониторинг не мог подтвердить работу VPN 2 минуты.", self.events[-1][0])
            self.assertEqual(sum(mid is None for _,mid in self.events), 2)

    async def test_mismatch_then_direct_then_full_outage(self):
        for t in (0,30):
            await self.step(t, XRAY="exit")
        self.assertIn("отличается от ожидаемого",self.events[0][0])
        self.assertNotIn("в обход",self.events[0][0])
        await self.step(60, XRAY={"at":NOW+60,"result":"exit","direct":True})
        self.assertIn("в обход VPN",self.events[-1][0])
        for t in (90,120,150):
            await self.step(t,XRAY="down")
        self.assertIsNone(self.events[-1][1])
        self.assertEqual(len(self.events),3)

    async def test_one_hour_reminder_once(self):
        self.setup_plan({"XRAY":600})
        for i in range(10):
            await self.step(i*600,XRAY="exit")
        self.assertEqual([mid for _,mid in self.events],[None,None])
        self.assertIn("Напоминание",self.events[-1][0])

    async def test_intermittent_failure_requires_evidence(self):
        for t,result in enumerate(["ok"]*5+["down","ok","down","ok","down"]):
            await self.step(t*30, XRAY=result)
        self.assertEqual(len(self.events),1)
        self.assertIn("нестабильно",self.events[-1][0])
        for t in range(10,14):
            await self.step(t*30,XRAY="ok")
        self.assertEqual(len(self.events),1)
        await self.step(420,XRAY="ok")
        self.assertIn("стабилизировалось",self.events[-1][0])
        for t in range(15,35):
            await self.step(t*30,XRAY="control" if t%2 else "ok")
        self.assertEqual(len(self.events),2)

    async def test_pilot_paths_are_independent(self):
        spec = json.loads(Path(__file__).with_name("pilot.example.json").read_text())
        self.plan = Plan.load(spec | ROUTE, 10, 20)
        for node in self.plan.nodes:
            for profile in self.plan.nodes[node]["streams"]:
                directory = self.inbox / node / profile
                directory.mkdir(parents=True)
                for t in (0, 120):
                    probe.emit(directory, NOW + t, "ok" if node == "edge-a" else "down")
        await self.step(120)
        self.assertEqual(len(self.events), 1)
        self.assertIn("edge-b", self.events[0][0])
        self.assertNotIn("edge-a", self.events[0][0])


class ExternalTests(unittest.TestCase):
    def test_control_and_target(self):
        for replies, expected in [
            ([True, True, True], "ok"),
            ([True, False, True], "down"),
            ([False], "control"),
            ([True, False, False], "control"),
        ]:
            calls = []

            def fake(target):
                calls.append(target)
                return replies.pop(0)

            result = https_probe.check(
                "https://service.invalid/ready", "https://control.invalid/", fake
            )
            self.assertEqual(result, expected)
            self.assertEqual(calls[0], ("control.invalid", "/"))
            self.assertEqual(replies, [])

    def test_unavailable_denied_or_same_host(self):
        for url in (
            "",
            "http://target.invalid",
            "https://a:b@target.invalid",
            "https://target.invalid/?token=0",
            "https://control.invalid/path",
        ):
            calls = []
            self.assertEqual(
                https_probe.check(url, "https://control.invalid/", calls.append), "checker"
            )
            self.assertFalse(calls)

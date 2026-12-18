"""Offline pilot contract. Synthetic configure responses only."""

import json
import unittest
from pathlib import Path

import probe
from src.monitoring.observer import Plan
from test_monitor import ROUTE
from test_selection import DIGEST

ROOT = Path(__file__).parent


class EdgeB(unittest.TestCase):
    def test_disabled_route_and_cadence(self):
        raw = json.loads((ROOT / "edge-b.example.json").read_text())
        with self.assertRaises(ValueError):
            Plan.load(raw, ROUTE["owner"], ROUTE["bot"])
        plan = Plan.load(raw | ROUTE, ROUTE["owner"], ROUTE["bot"])
        env = dict(row.split("=", 1) for row in
                   (ROOT / "edge-b.example.env").read_text().splitlines())
        self.assertEqual(list(plan.nodes), ["edge-b"])
        self.assertEqual(plan.nodes["edge-b"]["streams"],
                         {env["PROTOCOL"] + ".a": int(env["CHECK_SECONDS"])})
        for key in ("PROFILE_INDEX", "PROFILE_DESCRIPTION", "CONFIG_SHA256"):
            self.assertFalse(env[key])
            self.assertIn(key + ":?", (ROOT / "edge-b.override.yml").read_text())

    def test_shared_subscription(self):
        profiles = [dict(index=i, protocol="XRAY", description=name)
                    for i, name in enumerate(["other-lab", "second-lab"])]
        cfg = dict(profiles=profiles, digest=DIGEST)
        pin = ("1", DIGEST, "second-lab")
        self.assertIs(probe.choose(cfg, "XRAY", pin), profiles[1])
        for labels in (["second-lab", "other-lab"], ["other-lab"], ["second-lab"] * 2):
            cfg["profiles"] = [dict(index=i, protocol="XRAY", description=name)
                               for i, name in enumerate(labels)]
            with self.assertRaises(probe.SelectionError):
                probe.choose(cfg, "XRAY", pin)

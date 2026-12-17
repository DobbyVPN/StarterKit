"""Synthetic inventories only. No CLI, traffic or keys."""

import json
import tempfile
import unittest
from pathlib import Path

import probe
from test_monitor import Backend, EXIT, HOST, NOW

DIGEST = "a" * 64
A = dict(index=0, protocol="XRAY", description="lab-a")
B = dict(index=1, protocol="XRAY", description="lab-b")
PIN = ("1", DIGEST, "lab-b")


class Shared(Backend):
    def __init__(self, profiles, drift=False):
        super().__init__()
        self.profiles = profiles
        self.drift = drift

    def __call__(self, action, *args):
        data = super().__call__(action, *args)
        data["digest"] = DIGEST
        if action == "configure":
            data["profiles"] = self.profiles
        if action == "start":
            self.index = int(args[1])
        if self.live:
            item = self.profiles[self.index]
            if action == "snapshot" and self.drift:
                item = dict(item, description="changed")
            data.update(active_index=self.index, active_profile=item, active_digest=DIGEST)
        return data


class SharedTests(unittest.TestCase):
    def run_case(self, profiles, pin=PIN, drift=False, exit_value=EXIT):
        backend = Shared(profiles, drift)
        result = probe.check(
            "XRAY", str(EXIT), iter([HOST, exit_value, HOST]).__next__, backend, pin
        )
        self.assertFalse(backend.live)
        return result, [c for c in backend.calls if c[0] == "start"]

    def test_equal_protocols(self):
        for index, label in [("0", "lab-a"), ("1", "lab-b")]:
            result, starts = self.run_case([A, B], (index, DIGEST, label))
            self.assertEqual(result, "ok")
            self.assertEqual(
                starts,
                [("start", "--profile", index, "--session-id", "test", "--config-digest", DIGEST)],
            )

    def test_no_guessing(self):
        for profiles in (
            [],
            [A],
            [B, A],
            [dict(B, index=0), dict(A, index=1)],
            [A, dict(B, index=0)],
            [A, dict(B, index=True)],
            [dict(A, description="lab-b"), B],
            [A, dict(B, protocol="OUTLINE")],
            [A, dict(B, description="")],
            [A, None],
        ):
            self.assertEqual(self.run_case(profiles), ("selection", []))

    def test_missing_partial_or_changed_pin(self):
        for pin in (
            None,
            ("0", DIGEST, "lab-b"),
            ("1", "b" * 64, "lab-b"),
            ("", DIGEST, "lab-b"),
            ("01", DIGEST, "lab-b"),
            ("1", "", "lab-b"),
            ("1", DIGEST, ""),
        ):
            self.assertEqual(self.run_case([A, B], pin), ("selection", []))
        self.assertEqual(self.run_case([A], PIN), ("selection", []))

    def test_snapshot_drift_and_exit(self):
        self.assertEqual(self.run_case([A, B], drift=True)[0], "checker")
        self.assertEqual(self.run_case([A, B], exit_value=HOST)[0], "exit")

    def test_redaction(self):
        result, starts = self.run_case([A, dict(B, description="https://lab.invalid/secret")])
        self.assertFalse(starts)
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp), NOW, result)
            self.assertEqual(
                json.loads(next(Path(tmp).glob("*.json")).read_text()),
                {"at": NOW, "result": "selection"},
            )

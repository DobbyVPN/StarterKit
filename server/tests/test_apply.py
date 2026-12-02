"""Unit tests for dobby-keys-apply. Standard library only: python3 -m unittest discover server/tests"""

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "dobby-keys-apply"
loader = importlib.machinery.SourceFileLoader("dobby_keys_apply", str(SCRIPT))
spec = importlib.util.spec_from_loader("dobby_keys_apply", loader)
apply = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
sys.modules["dobby_keys_apply"] = apply
loader.exec_module(apply)

A, B, C = "a" * 32, "b" * 32, "c" * 32


def doc(generation=100, users=(A, B), **extra):
    data = {"schema": 1, "generation": generation, "users": list(users), **extra}
    return json.dumps(data).encode()


class ParseTests(unittest.TestCase):
    def test_accepts_the_agreed_format_and_sorts(self):
        keys = apply.parse(doc(users=(B, A)))
        self.assertEqual(keys, apply.KeyList(100, (A, B)))

    def test_rejects(self):
        cases = {
            "not json": b"{",
            "not an object": b"[]",
            "extra field": doc(extra="x"),
            "wrong schema": json.dumps({"schema": 2, "generation": 1, "users": [A]}).encode(),
            "generation is text": json.dumps({"schema": 1, "generation": "1", "users": [A]}).encode(),
            "generation is bool": json.dumps({"schema": 1, "generation": True, "users": [A]}).encode(),
            "empty list": doc(users=()),
            "uppercase key": doc(users=("A" * 32,)),
            "short key": doc(users=("a" * 31,)),
            "44 characters": doc(users=("a" * 44,)),
            "path in a key": doc(users=("../../etc/passwd",)),
            "duplicate": doc(users=(A, A)),
            "number as key": json.dumps({"schema": 1, "generation": 1, "users": [1]}).encode(),
            "too large": b" " * (apply.MAX_BYTES + 1),
        }
        for name, raw in cases.items():
            with self.subTest(name), self.assertRaises(apply.Rejected):
                apply.parse(raw)


class DecideTests(unittest.TestCase):
    def last(self, generation=100, users=(A, B), ok=True):
        return apply.Applied(apply.KeyList(generation, users), ok)

    def test_first_list_is_applied(self):
        self.assertTrue(apply.decide(apply.KeyList(1, (A,)), None))

    def test_newer_generation_is_applied(self):
        self.assertTrue(apply.decide(apply.KeyList(101, (A,)), self.last()))

    def test_identical_repeat_does_nothing(self):
        self.assertFalse(apply.decide(apply.KeyList(100, (A, B)), self.last()))

    def test_identical_repeat_retries_a_failed_apply(self):
        self.assertTrue(apply.decide(apply.KeyList(100, (A, B)), self.last(ok=False)))

    def test_older_generation_is_rejected(self):
        with self.assertRaises(apply.Rejected):
            apply.decide(apply.KeyList(99, (A, B, C)), self.last())

    def test_same_generation_with_other_keys_is_rejected(self):
        with self.assertRaises(apply.Rejected):
            apply.decide(apply.KeyList(100, (A,)), self.last())


class RunTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.upload = self.dir / "inbox" / "users.json"
        self.upload.parent.mkdir()
        self.state = self.dir / "state"
        self.output = self.dir / "out" / "users.json"
        self.calls = self.dir / "calls"
        self.salt = f"sh -c 'echo run >> {self.calls}; exit ${{SALT_RC:-0}}'"

    def run_once(self):
        return apply.run(self.upload, self.state, self.output, self.salt)

    def salt_runs(self):
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def test_no_upload_changes_nothing(self):
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.salt_runs(), 0)
        self.assertFalse(self.output.exists())

    def test_new_generation_applies_once_and_repeat_does_nothing(self):
        self.upload.write_bytes(doc(100, (B, A)))
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(json.loads(self.output.read_text()), {"generation": 100, "users": [A, B]})
        self.run_once()
        self.assertEqual(self.salt_runs(), 1)
        self.upload.write_bytes(doc(101, (A,)))
        self.run_once()
        self.assertEqual(self.salt_runs(), 2)
        self.assertEqual(json.loads(self.output.read_text())["users"], [A])

    def test_invalid_empty_or_older_changes_nothing(self):
        self.upload.write_bytes(doc(100))
        self.run_once()
        before = self.output.read_text()
        for raw in (b"garbage", doc(200, ()), doc(99, (C,))):
            self.upload.write_bytes(raw)
            self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.salt_runs(), 1)
        self.assertEqual(self.output.read_text(), before)

    def test_failed_salt_is_retried_on_the_next_run(self):
        self.upload.write_bytes(doc(100))
        os.environ["SALT_RC"] = "3"
        try:
            self.assertEqual(self.run_once(), 1)
        finally:
            del os.environ["SALT_RC"]
        self.assertEqual(self.run_once(), 0)  # same file, e.g. at the next start
        self.assertEqual(self.salt_runs(), 2)
        self.run_once()
        self.assertEqual(self.salt_runs(), 2)

    def test_a_link_in_place_of_the_upload_is_not_followed(self):
        secret = self.dir / "secret.json"
        secret.write_bytes(doc(100))
        self.upload.symlink_to(secret)
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.salt_runs(), 0)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()

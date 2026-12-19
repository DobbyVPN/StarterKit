"""Offline regression for the gateway's actual script entry point."""

import importlib.util
import os
import time
import runpy
import socketserver
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class GuardStartup(unittest.TestCase):
    def test_https_client_remains_available_after_startup(self):
        script = Path(__file__).parent / "runtime" / "guard.py"
        with (
            patch.dict(os.environ, MODE="simulation"),
            patch("os.umask"),
            patch.object(Path, "unlink"),
            patch.object(socketserver.UnixStreamServer, "__init__", return_value=None),
            patch.object(socketserver.UnixStreamServer, "serve_forever"),
            patch("threading.Thread.start"),
        ):
            gateway = runpy.run_path(str(script), run_name="__main__")
        # Construct the client without connecting or reading any credentials.
        client = gateway["http"].client.HTTPSConnection("example.invalid", timeout=1)
        self.assertIsNone(client.sock)
        client.close()


class OwnerCheck(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).parent / "runtime" / "guard.py"
        spec = importlib.util.spec_from_file_location("test_gateway", path)
        self.guard = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, MODE="simulation"):
            spec.loader.exec_module(self.guard)
        self.guard.current = {"until": time.monotonic() + 45, "renewed": True}
        self.guard.DEMO = False
        self.guard.MODE = "browser"
        self.guard.post = Mock(return_value={"token": "synthetic"})
        self.client = self.enterContext(patch("http.client.HTTPSConnection"))
        self.conn = self.client.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"inn":"000000000000","other":"private"}'
        self.body = {"refreshToken": "test", "deviceInfo": {}}

    def test_missing_inn_uses_private_profile_once(self):
        self.assertEqual(self.guard.refresh(self.body), {"token": "synthetic"})
        self.client.assert_called_once_with(self.guard.HOST, timeout=10)
        self.conn.request.assert_called_once_with(
            "GET", "/api/v1/user", headers={"Authorization": "Bearer synthetic", "Accept": "application/json"}
        )
        self.conn.close.assert_called_once()
        self.assertIn("identity", self.guard.current)
        self.assertNotIn("other", self.guard.current)

    def test_direct_and_nested_owner_need_no_profile(self):
        for fields in ({"inn": self.guard.INN}, {"profile": {"inn": self.guard.INN}}):
            self.guard.current = {"until": time.monotonic() + 45}
            self.guard.post.return_value = dict(token="synthetic", **fields)
            self.guard.refresh(self.body)
            self.assertIn("identity", self.guard.current)
        self.client.assert_not_called()

    def test_conflict_cannot_fall_back(self):
        self.guard.post.return_value = dict(token="test", inn=self.guard.INN, profile={"inn": "111111111111"})
        with self.assertRaises(ValueError):
            self.guard.refresh(self.body)
        self.client.assert_not_called()
        self.assertNotIn("identity", self.guard.current)

    def test_invalid_profiles_block_and_do_not_retry(self):
        for status, raw in [(403, b"{}"), (302, b"{}"), (200, b"{}"),
                            (200, b'{"inn":"111111111111"}'), (200, b'{"inn":0}'),
                            (200, b'{"inn":"000000000000","inn":"000000000000"}'),
                            (200, b"x" * 32769)]:
            with self.subTest(status=status, length=len(raw)):
                self.guard.current = {"until": time.monotonic() + 45}
                self.conn.reset_mock()
                self.response.status = status
                self.response.read.return_value = raw
                for _ in range(2):
                    with self.assertRaises((ValueError, KeyError)):
                        self.guard.verify_owner(self.guard.current, "Bearer synthetic")
                self.assertNotIn("identity", self.guard.current)
                self.conn.request.assert_called_once()
                self.conn.close.assert_called_once()

    def test_profile_timeout_fails_closed(self):
        self.conn.getresponse.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.guard.refresh(self.body)
        self.conn.close.assert_called_once()
        self.assertNotIn("identity", self.guard.current)

    def test_expired_job_does_not_read_profile(self):
        self.guard.current["until"] = time.monotonic() - 1
        with self.assertRaises(ValueError):
            self.guard.verify_owner(self.guard.current, "Bearer synthetic")
        self.client.assert_not_called()

    def prepare_sale(self):
        self.guard.current.update(used=False, job={"amount": "199.00"})
        return dict(
            services=[dict(name=self.guard.SERVICE, quantity=1, amount="199.00")],
            totalAmount="199.00",
            paymentType="CASH",
            client={"incomeType": "FROM_INDIVIDUAL"},
        )

    def test_changed_authorization_after_owner_check_is_rejected(self):
        sale = self.prepare_sale()
        self.guard.refresh(self.body)
        with self.assertRaises(ValueError):
            self.guard.submit(sale, "Bearer changed")
        self.conn.request.assert_called_once()
        self.guard.post.assert_called_once_with("auth/token", self.body)
        self.assertFalse(self.guard.current["used"])

    def test_restored_session_cannot_submit_for_another_owner(self):
        self.guard.current["renewed"] = False
        self.response.read.return_value = b'{"inn":"111111111111"}'
        sale = self.prepare_sale()
        with self.assertRaises(ValueError):
            self.guard.submit(sale, "Bearer synthetic")
        self.conn.request.assert_called_once()
        self.guard.post.assert_not_called()
        self.assertFalse(self.guard.current["used"])


if __name__ == "__main__":
    unittest.main()

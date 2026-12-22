"""Offline regression for the gateway's actual script entry point."""

from datetime import datetime, timezone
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

    lookup = "/api/v1/incomes?from=start&to=end&limit=5&offset=0&sortBy=operation_time%3Adesc"

    def prepare_lookup(self):
        sale = self.prepare_sale()
        self.guard.refresh(self.body)
        self.guard.current["job"]["paid"] = datetime.now(timezone.utc).isoformat()
        return sale

    def test_lookup_redacts_details_and_uses_server_dates(self):
        self.prepare_lookup()
        self.response.read.return_value = b'{"hasMore":false,"content":[{"totalAmount":"555","note":"private"}]}'
        result = self.guard.preflight(self.lookup, "Bearer synthetic")
        self.assertEqual(result, dict(content=[{}],currentLimit=5,currentOffset=0,hasMore=False))
        method,url = self.conn.request.call_args.args
        self.assertEqual(method,"GET")
        self.assertTrue(url.startswith("/api/v1/incomes?"))
        self.assertNotIn("start",url)
        self.assertNotIn("end",url)
        self.conn.request.reset_mock()
        with self.assertRaises(ValueError):
            self.guard.preflight(self.lookup,"Bearer another")
        self.assertEqual(self.guard.preflight(self.lookup,"Bearer synthetic"),result)
        self.conn.request.assert_not_called()
        with self.assertRaises(ValueError):
            self.guard.preflight(self.lookup,"Bearer synthetic")

    def test_same_price_only_excludes_another_confirmed_payment(self):
        guard = self.guard
        self.prepare_lookup()
        guard.current["job"]["payment"] = "next"
        row = dict(totalAmount="199", approvedReceiptUuid="known001")
        first = dict(payment="first")
        link = guard.reference(row["approvedReceiptUuid"])
        self.assertFalse(guard.other_sale(first, row))
        guard.remember_sale(first, link)
        self.assertFalse(guard.other_sale(first, row))
        with self.assertRaises(ValueError):
            guard.remember_sale(guard.current["job"], link)
        with patch.object(guard, "recent_sales", return_value=dict(content=[row], hasMore=False)):
            self.assertEqual(guard.preflight(self.lookup, "Bearer synthetic")["content"], [{}])
        with patch.object(guard.time, "monotonic", return_value=time.monotonic()+700):
            self.assertFalse(guard.other_sale(guard.current["job"], row))
        guard.confirmed.clear()
        self.assertFalse(guard.other_sale(guard.current["job"], row))

    def test_unknown_same_price_still_blocks_even_with_known_neighbor(self):
        self.prepare_lookup()
        guard = self.guard
        guard.current["job"]["payment"] = "next"
        guard.remember_sale(dict(payment="first"), guard.reference("known001"))
        rows = [dict(totalAmount="199", approvedReceiptUuid=n) for n in ("known001","unknown2")]
        with patch.object(guard, "recent_sales", return_value=dict(content=rows, hasMore=False)):
            with self.assertRaises(ValueError):
                guard.preflight(self.lookup, "Bearer synthetic")
        self.assertFalse(guard.current.get("checked"))

    def test_repeat_expires(self):
        self.prepare_lookup()
        self.response.read.return_value=b'{"content":[],"hasMore":false}'
        self.guard.preflight(self.lookup,"Bearer synthetic")
        self.guard.current["cached"]-=21
        with self.assertRaises(ValueError):
            self.guard.preflight(self.lookup,"Bearer synthetic")

    def test_recovery_requires_exact_receipt_and_cannot_submit(self):
        sale=self.prepare_lookup()
        job=self.guard.current["job"]
        job["lookup"]=True
        self.guard.current["checked"]=True
        with self.assertRaises(ValueError):
            self.guard.submit(sale,"Bearer synthetic")
        self.guard.post.assert_called_once()  # refresh only
        row=dict(operationTime=job["paid"],totalAmount=199,cancellationInfo=None,
                 incomeType="FROM_INDIVIDUAL",services=sale["services"],approvedReceiptUuid="example123")
        def match(rows,more=False):
            return self.guard.existing(job,dict(content=rows,hasMore=more))
        self.assertTrue(match([row]).endswith("/example123/print"))
        self.assertIsNone(match([]))
        for rows in ([row,row],[dict(row,operationTime="2024-01-01T01:02:03+00:00")],
                     [dict(row,cancellationInfo={})],[dict(row,services=[])],
                     [dict(row,approvedReceiptUuid="../escape")],[dict(row,incomeType="OTHER")],
                     [dict(row,services=[dict(sale["services"][0],name="wrong")])]):
            with self.assertRaises(ValueError):
                match(rows)
        with self.assertRaises(ValueError):
            match([row],True)

    def test_no_submission_without_preflight(self):
        sale = self.prepare_lookup()
        with self.assertRaises(ValueError):
            self.guard.submit(sale,"Bearer synthetic")
        self.assertFalse(self.guard.current["used"])

    def test_duplicate_and_incomplete_lookup_stop_before_submission(self):
        for raw in [b'{"hasMore":false,"content":[{"totalAmount":"199.00"}]}',
                    b'{"hasMore":true,"content":[]}', b'{"content":[]}',
                    b'{"hasMore":false,"content":[{}]}']:
            with self.subTest(raw=raw):
                self.guard.current={"until":time.monotonic()+45, "renewed":True}
                self.response.read.return_value=b'{"inn":"000000000000"}'
                self.prepare_lookup()
                self.response.read.return_value=raw
                with self.assertRaises((ValueError,KeyError)):
                    self.guard.preflight(self.lookup,"Bearer synthetic")
                self.assertFalse(self.guard.current.get("checked"))

    def test_lookup_rejects_modified_query_and_wrong_owner(self):
        self.prepare_lookup()
        for path in [self.lookup+"&offset=1",self.lookup.replace("limit=5","limit=100"),
                     self.lookup.replace("offset=0","offset=5")]:
            with self.assertRaises(ValueError):
                self.guard.preflight(path,"Bearer synthetic")
        with self.assertRaises(ValueError):
            self.guard.preflight(self.lookup,"Bearer changed")
        self.conn.request.assert_called_once()

    def test_nonempty_buyer_fields_rejected(self):
        sale = self.prepare_lookup()
        self.guard.current["checked"]=True
        for key in ["inn","contactPhone","displayName","extra"]:
            sale["client"]={"incomeType":"FROM_INDIVIDUAL",key:"unwanted"}
            with self.assertRaises(ValueError):
                self.guard.submit(sale,"Bearer synthetic")
            self.assertFalse(self.guard.current["used"])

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

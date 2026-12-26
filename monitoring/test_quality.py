import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import probe
from src.monitoring.engine import accept, problems, valid, watchdog
from src.monitoring.quality import quality
from test_monitor import Backend, HOST, EXIT, NOW


class QualityTests(unittest.TestCase):
    def test_wire_and_legacy(self):
        backend = Backend()
        report = probe.checked_result("XRAY", EXIT, lambda: EXIT if backend.live else HOST, backend, None)
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, DOBBY_PROBE_TIMING="1"):
            probe.emit(Path(root),NOW,report)
            row=json.loads((Path(root)/f"{NOW}.json").read_text())
        self.assertTrue(valid("XRAY",row))
        self.assertEqual(row["result"],"ok")
        self.assertEqual(set(row),{"at","result","timing"})
        self.assertTrue(valid("XRAY",{"at":NOW,"result":"ok"}))
        for bad in ([True,2,1],[-1,1,1],[5,9,2],["secret",0,1],[],None):
            self.assertFalse(valid("XRAY",dict(row,timing=bad)))

    def test_dns_with_successful_fallback(self):
        backend=Backend()
        def read():
            return {"primary":"dns_timeout","backup":EXIT} if backend.live else {"primary":HOST,"backup":HOST}
        report=probe.checked_result("XRAY",EXIT,read,backend,None)
        self.assertEqual(report.result,"ok")
        self.assertTrue(report.dns_error)

    def test_rates_unknown_duplicate_expiration(self):
        state={}
        for at,result in [(NOW-86400,"exit"),(NOW-3600,"down"),(NOW-15,"control"),(NOW,"ok"),(NOW,"ok")]:
            accept(state,"XRAY",dict(at=at,result=result,timing=[1500,81,int(result=="control")]),120)
        output="\n".join(quality([state],NOW))
        for detail in ("100,0% (1/1)","50,0% (1/2)","Без результата за час — 1","1,50 с","81 мс","DNS через VPN — 1"):
            self.assertIn(detail,output)
        self.assertFalse(quality([state],NOW+86400))

    def test_slow_requires_fresh_recovery(self):
        state={}
        def sample(i,delay):
            accept(state,"XRAY",dict(at=NOW+i,result="ok",timing=[delay,110,0]),120)
        for i in [0,1]:
            sample(i,10001)
        self.assertNotIn("slow",problems({"XRAY":state}))
        sample(2,10001)
        sample(3,500)
        watchdog(state,"XRAY",NOW+150,120)
        sample(151,500)
        self.assertIn("slow",problems({"XRAY":state}))
        sample(152,500)
        self.assertNotIn("slow",problems({"XRAY":state}))

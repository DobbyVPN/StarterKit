"""Synthetic diagnostics only. No live DNS or HTTP requests."""
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ip_check
import probe
from src.monitoring.engine import accept, valid, problems
from src.monitoring.evidence import stats, compare
from src.monitoring.observer import read_record, with_evidence, message
from src.monitoring.ip_status import remember, incident
from test_monitor import NOW


class Evidence(unittest.TestCase):
    def test_subprocess_trace_is_sanitized_and_bounded(self):
        target = "https://private.invalid/private"
        raw = b"@dns:1\ndns\n@dns:1000000001\ndns\n@EAI_AGAIN:2000000001\ndns\n"
        with patch("ip_check.subprocess.run", return_value=subprocess.CompletedProcess([],0,raw)):
            answer=ip_check.bounded(target)
        self.assertEqual(answer.detail[-1],[1000,1000])
        self.assertEqual(answer.detail[3],"EAI_AGAIN")
        self.assertEqual(ip_check.error_code(socket.gaierror(socket.EAI_AGAIN,"secret")),"EAI_AGAIN")
        report=probe.Report(result="control")
        for stage in ("before","vpn","vpn","after"):
            report.observe(lambda **kw:dict.fromkeys(("primary","backup","country"),answer),
                           stage,country=stage=="vpn")
        with tempfile.TemporaryDirectory() as tmp:
            probe.emit(Path(tmp),NOW,report)
            row=read_record(Path(tmp)/f"{NOW}.json")
        self.assertNotIn("private",json.dumps(row))
        self.assertTrue(valid("XRAY.a",row))
        self.assertEqual(len(row["calls"]),10)
        for i in range(8):
            bad=json.loads(json.dumps(row))
            bad["calls"][0][i]="<secret>"
            self.assertFalse(valid("XRAY.a",bad))

    def test_shared_dns(self):
        states={"XRAY.a":{}, "XRAY.b":{}, "OUTLINE.a":{}}
        node={"streams":states}
        for at in (NOW, NOW+120):
            for name in states:
                row=dict(at=at,cycle=at,result="ok")
                if name.startswith("XRAY"):
                    row.update(result="control",timing=[412,5400,1],dns_retry_ms=0,stub=True,
                               non_ru=dict(ip="unknown",country=None,after="restored"),
                               issues={k:["vpn","dns"] for k in ("primary","backup","country")},
                               calls=[["vpn","primary","ipify","dns","dns","EAI_AGAIN",2001,[1000,1000]]])
                self.assertTrue(valid(name,row))
                accept(states[name],name,row,330)
                remember(node,name)
        detail=incident(node)
        body,_=with_evidence(node,"control",{},message(node,"lab","control",detail,at),detail)
        for part in ("Проверка","Ожидалось","Получено","Ошибка DNS через VPN","EAI_AGAIN",
                     "api.ipify.org","Успешно — 1","<blockquote expandable>","5,40"):
            self.assertIn(part,body)
        self.assertLess(len(body),4096)
        self.assertIn("без подтверждения — 1",compare(states,["XRAY.a","XRAY.b"],NOW))

    def test_periods_and_baseline(self):
        state={}
        for i,(age,ms) in enumerate([(605000,1),(86500,20),(4000,50),(360,910),
                                     (240,4619),(120,6019),(0,4506)]):
            row=dict(at=NOW-age,result="ok",timing=[710,ms,int(i==5)])
            if i==5:
                row.update(dns_retry_ms=900)
            accept(state,"XRAY",row,330)
        self.assertEqual([stats(state,NOW,p)["total"] for p in (3600,86400,604800)],[4,5,6])
        self.assertEqual(stats(state,NOW,3600)["recovered"],1)
        self.assertEqual(stats(state,NOW,3600)["errors"],[1,0,0,0])
        self.assertEqual(stats(state,NOW,3600)["response"],4562.5)
        body=problems({"XRAY":state})["slow"]
        self.assertIn("4,62 / 6,02 / 4,51",body)
        self.assertIn("0,91",body)

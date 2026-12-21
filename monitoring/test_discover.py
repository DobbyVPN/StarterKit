import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import discover
import probe
from test_selection import Shared, A, B, DIGEST, EXIT, HOST

spec = importlib.util.spec_from_file_location("seller_monitor",Path(__file__).resolve().parents[1]/"scripts/monitor.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class DiscoveryTests(unittest.TestCase):
    def test_inventory(self):
        backend=Shared([A,B])
        data=discover.discover(backend,lambda: EXIT if backend.live else HOST,DIGEST)
        self.assertEqual(len([c for c in backend.calls if c[0]=="start"]),4)
        self.assertFalse(backend.live)
        with tempfile.TemporaryDirectory() as tmp:
            profile=Path(tmp)/"service.toml"
            profile.write_bytes(b"sample")
            data["digest"]=hashlib.sha256(profile.read_bytes()).hexdigest()
            config=Path(tmp)/"candidate.json"
            config.write_text(json.dumps(data))
            route=setup.route(config,profile,1,2,-33333333,None,120)
            self.assertEqual(route["nodes"]["vpn"]["streams"],{"XRAY.p1":120,"XRAY.p2":120})
            for chat,topic in [(1,None),(-33333333,7)]:
                with self.assertRaises(ValueError):
                    setup.route(config,profile,1,2,chat,topic,120)
            profile.write_bytes(b"different")
            with self.assertRaises(ValueError):
                setup.route(config,profile,1,2,-33333333,None,120)

    def test_unstable_or_direct(self):
        for seen in [HOST,"192.0.2.93"]:
            backend=Shared([A])
            with self.assertRaises(probe.Fault):
                discover.discover(backend,iter([HOST,HOST,EXIT,HOST,HOST,seen,HOST]).__next__,DIGEST)
            self.assertFalse(backend.live)

    def test_ambiguity_fails_before_connect(self):
        for items in [[A,dict(B,description=A["description"])],[dict(A,protocol="unknown")]]:
            backend=Shared(items)
            with self.assertRaises(probe.SelectionError):
                discover.discover(backend,lambda:HOST,DIGEST)
            self.assertFalse(any(c[0]=="start" for c in backend.calls))

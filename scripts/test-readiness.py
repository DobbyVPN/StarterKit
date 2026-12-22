import json
import time
import unittest
from unittest.mock import patch
from readiness import check, sales_check
from src.monitoring.observer import Plan
from src.monitoring.route import approval_key, new_approval, activation
from src.monitoring.status import status_key


class Readiness(unittest.TestCase):
    def test_sales(self):
        state = dict(preview=False, payments=True, offer=True, gateway=True)
        self.assertTrue(sales_check(state))
        for key in state:
            self.assertFalse(sales_check({**state, key: not state[key]}))
        self.assertFalse(sales_check(None))

    def test_partial_and_complete(self):
        cache = {}
        env = {"DOBBY_ACCESS_MODE":"manual"}
        self.assertFalse(check(cache,env))
        cache["starterkit:worker:tick"]="1"
        env["DOBBY_SFTP_HOST"]="example.invalid"
        cache["dobby:export:last"]=json.dumps({"at":time.time()})
        self.assertTrue(check(cache,env))
        cache["dobby:export:held"]="1"
        self.assertFalse(check(cache,env))
        del cache["dobby:export:held"]
        env.update(DOBBY_MONITOR_ENABLED="1", BOT_TOKEN="2:dummy", BOT_OWNER_ID="1")
        route=Plan(1,2,-12345,None,{"vpn":{"roles":["vpn-path"],"streams":{"XRAY.p1":120}}})
        with patch("readiness.configured",return_value=route):
            self.assertFalse(check(cache,env))
            key=new_approval(route)
            cache[approval_key(2)]=key
            self.assertFalse(check(cache,env))
            cache[status_key(route,activation(route,key))]="summary"
            self.assertTrue(check(cache,env))


if __name__=="__main__":
    unittest.main()

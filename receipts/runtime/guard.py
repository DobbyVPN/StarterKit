"""One isolated job, one browser, one final authorization. No automatic POST retries."""
import hashlib
import http.client
import json
import os
import re
import socket
import socketserver
import threading
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import UUID

MODE = os.environ["MODE"]
DEMO = MODE == "simulation"
HOST = "lknpd.nalog.ru"
SERVICE = "Услуга по оптимизации сетевого подключения"
INN = "000000000000" if DEMO else Path("/run/secrets/inn").read_text().strip()
MSK = timezone(timedelta(hours=3))
lock = threading.Lock()
current = None


def require(ok):
    if not ok:
        raise ValueError


def strict(items):
    result = dict(items)
    require(len(items)==len(result))
    return result


def decode(raw):
    require(0 < len(raw) <= 32768)
    obj = json.loads(raw, object_pairs_hook=strict)
    require(type(obj) is dict)
    return obj


def send(stream,obj):
    stream.write(json.dumps(obj).encode()+b'\n')
    stream.flush()


def post(route,body,auth=None):
    require(not DEMO and MODE=="browser" and route in ("auth/token","income"))
    headers={"Content-Type":"application/json","Accept":"application/json"}
    if auth:
        headers["Authorization"]=auth
    conn=http.client.HTTPSConnection(HOST,timeout=10)
    try:
        conn.request("POST","/api/v1/"+route,json.dumps(body).encode(),headers)
        r=conn.getresponse()
        require(r.status in (200,201))
        return decode(r.read(32769))
    finally:
        conn.close()


def profile_inn(auth):
    if DEMO:
        require(auth=="Bearer localonly")
        return "000000000000"
    require(MODE=="browser")
    conn=http.client.HTTPSConnection(HOST,timeout=10)
    try:
        conn.request("GET","/api/v1/user",headers={"Authorization":auth,"Accept":"application/json"})
        response=conn.getresponse()
        require(response.status==200)
        return decode(response.read(32769))["inn"]
    finally:
        conn.close()


def verify_owner(ctx,auth,ids=()):
    require(not ctx.get("owner_checked") and time.monotonic()<ctx["until"])
    ctx["owner_checked"]=True
    require(isinstance(auth,str) and re.fullmatch(r"Bearer [!-~]+",auth))
    # Never substitute a second source for a conflicting or malformed identity.
    if not ids:
        ids=[profile_inn(auth)]
    require(all(v==INN for v in ids) and time.monotonic()<ctx["until"])
    ctx["identity"]=hashlib.sha256(auth.encode()).digest()


def refresh(body):
    require(set(body)=={"refreshToken","deviceInfo"} and isinstance(body["deviceInfo"],dict))
    if DEMO:
        require(body["refreshToken"]=="test")
        data={"token":"localonly"}
    else:
        data=post("auth/token",body)
    require(isinstance(data.get("token"),str))
    profile=data.get("profile")
    require(profile is None or isinstance(profile,dict))
    ids=[v for v in (data.get("inn"),(profile or {}).get("inn")) if v is not None]
    verify_owner(current,"Bearer "+data["token"],ids)
    return data


def money(value):
    require(type(value) in (str,int,float) and re.fullmatch(r"[0-9]{1,7}(?:[.][0-9]{1,2})?",str(value)))
    return Decimal(str(value))


def submit(data,auth):
    ctx=current
    require(ctx and ctx.get("used") is False and time.monotonic()<ctx["until"])
    job=ctx["job"]
    require(set(data)<={"services","totalAmount","client","paymentType","requestTime",
                        "operationTime","ignoreMaxTotalIncomeRestriction"})
    require(data["client"]=={"incomeType":"FROM_INDIVIDUAL"} and data["paymentType"]=="CASH")
    require(data.get("ignoreMaxTotalIncomeRestriction",False) is False)
    item,=data["services"]
    require(set(item)=={"quantity","name","amount"} and type(item["quantity"]) is int
            and item["quantity"]==1 and item["name"]==SERVICE)
    require(money(item["amount"])==money(data["totalAmount"])==money(job["amount"]))
    if not ctx.get("renewed"):
        # A restored browser may already be signed in. Verify once for this job.
        verify_owner(ctx,auth)
    require(ctx.get("identity")==hashlib.sha256(auth.encode()).digest())
    ctx["used"]=True
    paid=datetime.fromisoformat(job["paid"])
    require(0 <= (datetime.now(timezone.utc)-paid).total_seconds() <= 300)
    send(ctx["out"],{"check":job["payment"]})
    require(decode(ctx["in"].readline(2049))=={"allow":job["payment"]})
    require(time.monotonic()<ctx["until"])
    payload=dict(paymentType="CASH",client={"incomeType":"FROM_INDIVIDUAL"},
                 operationTime=paid.astimezone(MSK).isoformat(),requestTime=datetime.now(MSK).isoformat(),
                 services=[dict(name=SERVICE,quantity=1,amount=job["amount"])],
                 totalAmount=job["amount"],ignoreMaxTotalIncomeRestriction=False)
    if DEMO:
        result={"approvedReceiptUuid":"demo"+UUID(job["payment"]).hex}
    else:
        require(os.getenv("NPD_BROWSER_RELEASE")=="confirmed")
        result=post("income",payload,auth)
    number=result["approvedReceiptUuid"]
    require(re.fullmatch(r"[a-zA-Z0-9_-]{6,64}",number))
    ctx["href"]=f"https://{HOST}/api/v1/receipt/{INN}/{number}/print"
    return result


class Quiet:
    def handle_error(self,*args): pass


class HTTP(Quiet,socketserver.UnixStreamServer): pass


class API(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        if not DEMO or self.path!="/sales/create":
            return self.send_error(403)
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(Path("/app/mock.html").read_bytes())

    def do_POST(self):
        try:
            self.connection.settimeout(8)
            require(self.headers.get_all("Origin")==["https://"+HOST])
            length,=self.headers.get_all("Content-Length")
            require(0<int(length)<=32768 and "Transfer-Encoding" not in self.headers)
            body=decode(self.rfile.read(int(length)))
            with lock:
                require(current and time.monotonic()<current["until"])
                if self.path=="/api/v1/auth/token":
                    require(not current.get("renewed") and not current.get("owner_checked"))
                    current["renewed"]=True
                    result=refresh(body)
                else:
                    require(self.path=="/api/v1/income")
                    auth,=self.headers.get_all("Authorization")
                    result=submit(body,auth)
            raw=json.dumps(result).encode()
        except Exception:
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Jobs(Quiet,socketserver.UnixStreamServer): pass


class Job(socketserver.StreamRequestHandler):
    def handle(self):
        global current
        self.connection.settimeout(8)
        require(DEMO or os.getenv("NPD_BROWSER_RELEASE")=="confirmed")
        job=decode(self.rfile.readline(2049))
        require(set(job)=={"payment","amount","service","shop","mode","paid"})
        require(job["mode"]==MODE and job["shop"]==os.environ["NPD_SHOP"])
        require(job["service"]==SERVICE and str(UUID(job["payment"]))==job["payment"])
        require(0<money(job["amount"])<=int(os.getenv("MAX_RUB","1799")))
        require(0 <= (datetime.now(timezone.utc)-datetime.fromisoformat(job["paid"])).total_seconds() <= 300)
        with lock:
            current={"job":job,"used":False,"until":time.monotonic()+45,
                     "in":self.rfile,"out":self.wfile}
        try:
            with socket.socket(socket.AF_UNIX) as browser:
                browser.settimeout(55)
                browser.connect("/driver/control.sock")
                browser.sendall((job["amount"]+"\n").encode())
                reply=decode(browser.makefile("rb").readline(2049))
            with lock:
                require(current["used"] and reply=={"href":current["href"]})
                send(self.wfile,dict(payment=job["payment"],amount=job["amount"],href=current["href"]))
        finally:
            with lock: current=None


if __name__=="__main__":
    require(MODE in ("simulation","browser") and re.fullmatch(r"[0-9]{12}",INN))
    require(DEMO or INN!="000000000000")
    os.umask(0o077)
    for path in ("/guard/api.sock","/jobs/issue.sock"):
        Path(path).unlink(missing_ok=True)
    api_server=HTTP("/guard/api.sock",API)
    threading.Thread(target=api_server.serve_forever,daemon=True).start()
    Jobs("/jobs/issue.sock",Job).serve_forever()

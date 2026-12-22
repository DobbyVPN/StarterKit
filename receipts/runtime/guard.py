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
from urllib.parse import parse_qs, urlencode

MODE = os.environ["MODE"]
DEMO = MODE == "simulation"
HOST = "lknpd.nalog.ru"
SERVICE = "Услуга по оптимизации сетевого подключения"
INN = "000000000000" if DEMO else Path("/run/secrets/inn").read_text().strip()
MSK = timezone(timedelta(hours=3))
lock = threading.Lock()
current = None

# Only receipts acknowledged directly by this gateway can be ruled out as
# duplicates of a different payment. Losing this cache must fail closed.
confirmed = {}
demo_history = []


def remember_sale(job, link):
    now = time.monotonic()
    for key, (_, expiry) in list(confirmed.items()):
        if expiry <= now:
            del confirmed[key]
    digest = hashlib.sha256(link.encode()).digest()
    require(digest not in confirmed)
    if len(confirmed) >= 128:
        # Forgetting an old receipt only makes future preflight more restrictive.
        del confirmed[next(iter(confirmed))]
    confirmed[digest] = (job["payment"], now + 660)


def other_sale(job, row):
    number = row.get("approvedReceiptUuid")
    if not number or not job.get("payment"):
        return False
    digest = hashlib.sha256(reference(number).encode()).digest()
    payment, expiry = confirmed.get(digest, (None, 0))
    return payment is not None and payment != job["payment"] and expiry > time.monotonic()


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


demo_logins=0

def refresh(body):
    global demo_logins
    require(set(body)=={"refreshToken","deviceInfo"} and isinstance(body["deviceInfo"],dict))
    if DEMO:
        require(body["refreshToken"]=="test")
        if os.getenv("SIM_SINGLE_LOGIN")=="yes":
            require(demo_logins==0)
            demo_logins+=1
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


def check_identity(ctx, auth):
    if not ctx.get("owner_checked"):
        verify_owner(ctx, auth)
    require(ctx.get("identity")==hashlib.sha256(auth.encode()).digest())


def recent_sales(paid, auth):
    # Never forward dates, offsets, filters or a URL supplied by the browser.
    if DEMO:
        return {"content": list(demo_history), "hasMore": False}
    require(MODE=="browser")
    def stamp(t):
        return t.astimezone(MSK).isoformat(timespec="milliseconds")
    query=urlencode({"from":stamp(paid-timedelta(minutes=1)),
                     "to":stamp(min(datetime.now(timezone.utc),paid+timedelta(minutes=5))),
                     "limit":5,"offset":0,"sortBy":"operation_time:desc"})
    conn=http.client.HTTPSConnection(HOST,timeout=8)
    try:
        conn.request("GET","/api/v1/incomes?"+query,
                     headers={"Accept":"application/json","Authorization":auth})
        response=conn.getresponse()
        require(response.status==200)
        return decode(response.read(32769))
    finally:
        conn.close()


def reference(number):
    require(type(number) is str and re.fullmatch(r"[a-zA-Z0-9_-]{6,64}",number))
    return f"https://{HOST}/api/v1/receipt/{INN}/{number}/print"


def existing(job,result):
    rows=result["content"]
    require(type(rows) is list and len(rows)<=5 and result["hasMore"] is False)
    same=[r for r in rows if money(r["totalAmount"])==money(job["amount"])]
    if not same:
        return None
    row,=same
    require(row["cancellationInfo"] is None and row["incomeType"]=="FROM_INDIVIDUAL")
    stamp=datetime.fromisoformat(row["operationTime"].replace("Z","+00:00"))
    require(stamp.tzinfo and abs((stamp-datetime.fromisoformat(job["paid"])).total_seconds())<1)
    item,=row["services"]
    require(item["name"]==SERVICE and money(item["amount"])==money(job["amount"]) and money(item["quantity"])==1)
    return reference(row["approvedReceiptUuid"])


def preflight(path,auth):
    ctx=current
    require(ctx and ctx.get("used") is False and time.monotonic()<ctx["until"])
    route,_,query=path.partition("?")
    require(route=="/api/v1/incomes" and len(query)<=512)
    params=parse_qs(query,strict_parsing=True,keep_blank_values=True,max_num_fields=5)
    require(set(params)=={"from","to","limit","offset","sortBy"})
    require(params["limit"]==["5"] and params["offset"]==["0"]
            and params["sortBy"]==["operation_time:desc"])
    check_identity(ctx,auth)
    if ctx.get("lookup_started"):
        require(ctx.get("checked") and not ctx.get("repeated") and time.monotonic()-ctx["cached"]<20)
        ctx["repeated"]=True
        return ctx["summary"]
    ctx["lookup_started"]=True
    job=ctx["job"]
    paid=datetime.fromisoformat(job["paid"])
    if job.get("lookup"):
        require(0 <= (datetime.now(timezone.utc)-paid).total_seconds() <= 86400)
        ctx["used"]=True
        history=recent_sales(paid,auth)
        require(time.monotonic()<ctx["until"])
        try:
            link=existing(job,history)
        except (ValueError,TypeError,KeyError,AttributeError):
            send(ctx["out"],dict(review=job["payment"]))
            raise
        if link:
            send(ctx["out"],dict(payment=job["payment"],amount=job["amount"],href=link))
        # Never let the form advance to the sale confirmation during recovery.
        raise ValueError
    require(0 <= (datetime.now(timezone.utc)-paid).total_seconds() <= 300)
    result=recent_sales(paid,auth)
    rows=result["content"]
    require(type(rows) is list and len(rows)<=5 and result["hasMore"] is False)
    for row in rows:
        require(money(row["totalAmount"])!=money(job["amount"]) or other_sale(job,row))
    require(time.monotonic()<ctx["until"])
    ctx["checked"]=True
    # The UI only needs to know whether to display the first-sale notice.
    ctx["cached"]=time.monotonic()
    ctx["summary"]=dict(content=[{}] if rows else [],currentOffset=0,currentLimit=5,hasMore=False)
    return ctx["summary"]


def submit(data,auth):
    ctx=current
    require(ctx and ctx.get("used") is False and time.monotonic()<ctx["until"])
    job=ctx["job"]
    require(not job.get("lookup"))
    require(set(data)<={"services","totalAmount","client","paymentType","requestTime",
                        "operationTime","ignoreMaxTotalIncomeRestriction"})
    client=data["client"]
    require(type(client) is dict and client.get("incomeType")=="FROM_INDIVIDUAL")
    require(set(client)<={"incomeType","contactPhone","inn","displayName"})
    require(all(v is None for k,v in client.items() if k!="incomeType"))
    require(data["paymentType"]=="CASH")
    require(data.get("ignoreMaxTotalIncomeRestriction",False) is False)
    item,=data["services"]
    require(set(item)=={"quantity","name","amount"} and type(item["quantity"]) is int
            and item["quantity"]==1 and item["name"]==SERVICE)
    require(money(item["amount"])==money(data["totalAmount"])==money(job["amount"]))
    check_identity(ctx,auth)
    require(ctx.get("checked") is True)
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
    # Persist the authoritative response without waiting for the browser to render.
    link=reference(result["approvedReceiptUuid"])
    remember_sale(job,link)
    if DEMO:
        demo_history.append(dict(totalAmount=job["amount"],approvedReceiptUuid=result["approvedReceiptUuid"]))
        del demo_history[:-5]
    send(ctx["out"],dict(payment=job["payment"],amount=job["amount"],href=link))
    return result


class Quiet:
    def handle_error(self,*args): pass


class HTTP(Quiet,socketserver.UnixStreamServer): pass


class API(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        if self.path.startswith("/api/v1/incomes?"):
            try:
                auth,=self.headers.get_all("Authorization")
                with lock:
                    raw=json.dumps(preflight(self.path,auth)).encode()
            except Exception:
                return self.send_error(403)
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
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
        fields={"payment","amount","service","shop","mode","paid"}
        require(set(job)==fields or (set(job)==fields|{"lookup"} and job["lookup"] is True))
        require(job["mode"]==MODE and job["shop"]==os.environ["NPD_SHOP"])
        require(job["service"]==SERVICE and str(UUID(job["payment"]))==job["payment"])
        require(0<money(job["amount"])<=int(os.getenv("MAX_RUB","1799")))
        require(0 <= (datetime.now(timezone.utc)-datetime.fromisoformat(job["paid"])).total_seconds() <= (86400 if job.get("lookup") else 300))
        with lock:
            current={"job":job,"used":False,"until":time.monotonic()+45,
                     "in":self.rfile,"out":self.wfile}
        try:
            with socket.socket(socket.AF_UNIX) as browser:
                browser.settimeout(55)
                browser.connect("/driver/control.sock")
                browser.sendall((job["amount"]+"\n").encode())
                browser.makefile("rb").readline(2049)  # Drain only. DOM links are not trusted.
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
